"""Fil rouge — Collecteur asynchrone OpenAgenda (séance 4). RENDU DE GROUPE.

Récupère tous les événements de l'agenda de la Métropole sur une période et les écrit en JSONL
(un événement brut par ligne), sans les modifier : le nettoyage est fait par transform/clean_events.py.

    python collecte/openagenda_collector.py --start 2025-01 --end 2026-11 --out data/raw/evenements_bruts.jsonl

Variables d'environnement (fichier .env, jamais commité) :
    OA_KEY   clé publique OpenAgenda (en mode secours : n'importe quelle valeur)
    OA_API   URL de l'API (défaut : API réelle ; secours : http://localhost:8765/openagenda/v2)

Choix techniques :
  - Pagination par curseur (« after ») : séquentielle par nature. On parallélise en découpant la période
    en FENÊTRES MENSUELLES, chacune suivie avec son propre curseur ; les fenêtres tournent en parallèle
    (asyncio.TaskGroup), le nombre de requêtes simultanées est borné par un Semaphore.
  - Retries : 429 (on respecte Retry-After), 5xx, timeouts et erreurs réseau -> backoff exponentiel + aléa.
    Les autres 4xx (clé invalide, requête fausse) ne sont pas réessayés.
  - Écriture : une seule tâche écrivain consomme une asyncio.Queue et écrit par lots (pas d'écritures
    concurrentes dans le fichier).
  - Reprise : les fenêtres terminées sont notées dans <out>.state.json. Relancer la commande ne recollecte
    que les fenêtres manquantes (--reset pour tout recommencer).
  - Un événement sur plusieurs mois apparaît dans plusieurs fenêtres : l'écrivain ne réécrit pas une
    version (uid, updatedAt) déjà écrite. Les vraies mises à jour (même uid, updatedAt différent) sont
    gardées : c'est au nettoyage de choisir la plus récente.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import time
from datetime import date
from pathlib import Path

import aiohttp

API = os.getenv("OA_API", "https://api.openagenda.com/v2")   # secours : API locale, voir secours/README.md
PAGE_SIZE = 100
MAX_RETRIES = 6
log = logging.getLogger("openagenda")
STATS = {"requetes": 0, "retries": 0}


class FatalHTTPError(Exception):
    """Erreur qu'il est inutile de réessayer (401, 403, 404…)."""


async def get_json(session: aiohttp.ClientSession, sem: asyncio.Semaphore, url: str, params) -> dict:
    """GET avec retries (429, 5xx, timeouts, erreurs réseau) et backoff exponentiel."""
    for attempt in range(1, MAX_RETRIES + 1):
        wait = None
        try:
            async with sem:
                STATS["requetes"] += 1
                async with session.get(url, params=params) as resp:
                    if resp.status == 200:
                        return await resp.json(content_type=None)
                    if resp.status == 429:
                        wait = float(resp.headers.get("Retry-After", 2 ** attempt))
                    elif resp.status < 500:
                        raise FatalHTTPError(f"HTTP {resp.status} sur {url} : {(await resp.text())[:200]}")
                    reason = f"HTTP {resp.status}"
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            reason = type(e).__name__
        if attempt == MAX_RETRIES:
            raise RuntimeError(f"échec après {MAX_RETRIES} tentatives ({reason}) : {url}")
        wait = wait if wait is not None else min(30, 2 ** attempt) * random.uniform(0.5, 1.5)
        STATS["retries"] += 1
        log.warning("%s -> nouvelle tentative %d/%d dans %.1f s", reason, attempt + 1, MAX_RETRIES, wait)
        await asyncio.sleep(wait)
    raise AssertionError("inaccessible")


async def agenda_uid(session, sem, slug: str) -> int:
    data = await get_json(session, sem, f"{API}/agendas", [("slug[]", slug)])
    agendas = data.get("agendas") or []
    if not agendas:
        raise SystemExit(f"agenda introuvable pour le slug « {slug} »")
    return agendas[0]["uid"]


async def collect_window(session, sem, uid: int, gte: str, lt: str, queue: asyncio.Queue) -> int:
    """Suit le curseur « after » jusqu'à la dernière page de la fenêtre [gte, lt[."""
    n, after, page = 0, None, 0
    while True:
        params = [("size", PAGE_SIZE), ("detailed", 1), ("timings[gte]", gte), ("timings[lte]", lt)]
        if after:
            params += [("after[]", str(v)) for v in after]
        data = await get_json(session, sem, f"{API}/agendas/{uid}/events", params)
        events = data.get("events") or []
        for ev in events:
            await queue.put(ev)
        n += len(events)
        page += 1
        after = data.get("after")
        if not after or not events:
            break
    log.info("fenêtre %s : %d événements en %d page(s)", gte[:7], n, page)
    return n


def month_windows(start: str, end: str) -> list[tuple[str, str]]:
    """'2025-01', '2025-03' -> [(2025-01-01, 2025-02-01), (2025-02-01, 2025-03-01), (2025-03-01, 2025-04-01)]."""
    y, m = map(int, start.split("-"))
    y_end, m_end = map(int, end.split("-"))
    out = []
    while (y, m) <= (y_end, m_end):
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        out.append((f"{date(y, m, 1).isoformat()}T00:00:00Z", f"{date(ny, nm, 1).isoformat()}T00:00:00Z"))
        y, m = ny, nm
    return out


async def writer(queue: asyncio.Queue, out: Path, seen: set, batch_size: int = 200) -> int:
    """Seule tâche qui écrit dans le fichier : écriture par lots, sans doublon (uid, updatedAt)."""
    written, buf = 0, []
    with out.open("a", encoding="utf-8") as f:
        while True:
            ev = await queue.get()
            if ev is not None:
                key = (ev.get("uid"), ev.get("updatedAt"))
                if key not in seen:
                    seen.add(key)
                    buf.append(json.dumps(ev, ensure_ascii=False))
            if buf and (ev is None or len(buf) >= batch_size):
                f.write("\n".join(buf) + "\n")
                f.flush()
                written += len(buf)
                buf = []
            queue.task_done()
            if ev is None:
                return written


async def main(a) -> dict:
    global API
    API = os.getenv("OA_API", API)                     # relu ici : le .env est chargé après l'import
    key = os.getenv("OA_KEY")
    if not key:
        raise SystemExit("variable OA_KEY absente (fichier .env) ; en mode secours : OA_KEY=secours")
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    state_path = out.with_suffix(out.suffix + ".state.json")
    if a.reset:
        out.unlink(missing_ok=True)
        state_path.unlink(missing_ok=True)
    done = set(json.loads(state_path.read_text())["fenetres_terminees"]) if state_path.exists() else set()
    seen = set()
    if out.exists():                                   # reprise : ce qui est déjà écrit n'est pas réécrit
        with out.open(encoding="utf-8") as f:
            seen = {(e.get("uid"), e.get("updatedAt")) for e in map(json.loads, filter(str.strip, f))}

    windows = [w for w in month_windows(a.start, a.end) if w[0] not in done]
    log.info("API %s : %d fenêtre(s) à collecter (%d déjà faites)", API, len(windows), len(done))
    t0 = time.perf_counter()
    sem = asyncio.Semaphore(a.concurrency)
    queue: asyncio.Queue = asyncio.Queue(maxsize=5_000)
    failed = []

    async def one(gte, lt):
        try:
            await collect_window(session, sem, uid, gte, lt, queue)
            done.add(gte)
            state_path.write_text(json.dumps({"fenetres_terminees": sorted(done)}, indent=1))
        except Exception as e:  # noqa: BLE001 — une fenêtre en échec n'arrête pas les autres
            failed.append(gte[:7])
            log.error("fenêtre %s en échec : %s (sera reprise au prochain lancement)", gte[:7], e)

    timeout = aiohttp.ClientTimeout(total=60)
    async with aiohttp.ClientSession(headers={"key": key}, timeout=timeout) as session:
        uid = await agenda_uid(session, sem, a.slug)
        writer_task = asyncio.create_task(writer(queue, out, seen))
        async with asyncio.TaskGroup() as tg:
            for gte, lt in windows:
                tg.create_task(one(gte, lt))
        await queue.put(None)                        # fin du flux pour l'écrivain
        written = await writer_task

    stats = {"agenda_uid": uid, "fenetres": len(windows), "fenetres_en_echec": failed,
             "evenements_ecrits": written, "requetes": STATS["requetes"], "retries": STATS["retries"],
             "duree_s": round(time.perf_counter() - t0, 1), "fichier": str(out)}
    log.info("terminé : %s", json.dumps(stats, ensure_ascii=False))
    if failed:
        raise SystemExit(f"{len(failed)} fenêtre(s) en échec : relancer la même commande pour les reprendre")
    return stats


def parse_args(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--slug", default="rouen-normandie-metropole")
    p.add_argument("--start", default="2025-01")
    p.add_argument("--end", default="2026-11")
    p.add_argument("--out", default="data/raw/evenements_bruts.jsonl")
    p.add_argument("--concurrency", type=int, default=4, help="requêtes simultanées maximum")
    p.add_argument("--reset", action="store_true", help="ignore la reprise et recollecte tout")
    return p.parse_args(argv)


if __name__ == "__main__":
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s | %(message)s")
    asyncio.run(main(parse_args()))

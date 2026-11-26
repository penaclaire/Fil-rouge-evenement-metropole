"""Pipeline ETL complet du fil rouge : collecte -> nettoyage -> quarantaine -> contrôles -> chargement
-> indice SQL -> contrôles -> exports + Dataset Card -> publication sur le Hub.

    python -m etl.run                                    # événements déjà collectés (data/raw/…)
    python -m etl.run --collect                          # lance d'abord le collecteur OpenAgenda
    python -m etl.run --comptages ../secours/synthetique/eco-counter-data.csv   # recharge aussi les comptages
    python -m etl.run --hub-repo <user>/metropole-evenements-indice --tag v1.0   # + publication

Chaque run écrit : logs/run_<id>.log, data/quarantine/evenements_<id>.jsonl, data/processed/ (Parquet +
README.md = Dataset Card) et run_report.json. Relancer le pipeline donne le même état (idempotent).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from transform.clean_events import load_jsonl, run as clean_run, validate_and_clean

from .card import build_card
from .config import RACINE, Config
from .load import (connect, load_events, load_referentiel, push_to_hub, reset_dir, run_sql_file,
                   write_quarantine, write_table)
from .quality import assert_quality, check_database, check_events

log = logging.getLogger("etl")


def setup_logging(cfg: Config, run_id: str) -> Path:
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.log_dir / f"run_{run_id}.log"
    logging.basicConfig(level=logging.INFO, force=True,
                        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(path, encoding="utf-8")])
    return path


def git_sha() -> str | None:
    try:
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], text=True, cwd=RACINE,
                                       stderr=subprocess.DEVNULL).strip()
    except Exception:  # noqa: BLE001
        return None


def query(cur, sql: str, params=None) -> list[dict]:
    cur.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def scalar(cur, sql: str) -> int:
    cur.execute(sql)
    return int(cur.fetchone()[0])


# Requêtes de résultats (mêmes définitions que R3 et R4 dans sql/fr_03_indice.sql)
SQL_TOP10 = """
WITH par_evenement AS (
    SELECT event_uid, avg(indice) AS indice_moyen, count(indice) AS nb_mesures
    FROM v_indice_evenement WHERE indice IS NOT NULL
    GROUP BY event_uid HAVING count(indice) >= 3
), classement AS (
    SELECT *, RANK() OVER (ORDER BY indice_moyen DESC) AS rang FROM par_evenement
)
SELECT c.rang, c.event_uid, e.title, v.name AS lieu, round(c.indice_moyen, 2)::float AS indice_moyen, c.nb_mesures
FROM classement c JOIN events e USING (event_uid) JOIN venues v USING (venue_id)
WHERE c.rang <= 10 ORDER BY c.rang, c.event_uid"""

SQL_COUVERTURE = """
WITH avec_indice AS MATERIALIZED (
    SELECT DISTINCT event_uid FROM v_indice_evenement WHERE indice IS NOT NULL
), ev AS (
    SELECT e.event_uid,
           EXISTS (SELECT 1 FROM event_zone z WHERE z.venue_id = e.venue_id AND z.sensor_kind = 'counter') AS a_compteur,
           e.event_uid IN (SELECT event_uid FROM avec_indice) AS a_indice
    FROM events e WHERE e.status IS DISTINCT FROM 'annule'
)
SELECT count(*) AS nb_evenements,
       count(*) FILTER (WHERE NOT a_compteur) AS sans_compteur_800m,
       round(100.0 * count(*) FILTER (WHERE NOT a_compteur) / count(*), 1)::float AS pct_sans_compteur,
       round(100.0 * count(*) FILTER (WHERE NOT a_indice) / count(*), 1)::float AS pct_sans_indice_calculable
FROM ev"""

SQL_MESURES = {
    "nb_heures_comptees": "SELECT count(*) FROM counts_hourly",
    "nb_passages_negatifs": "SELECT count(*) FROM counts_hourly WHERE passages < 0",
    "nb_lignes_event_zone": "SELECT count(*) FROM event_zone",
    "nb_indices": "SELECT count(*) FROM v_indice_detail WHERE indice IS NOT NULL",
    "nb_indices_zero": "SELECT count(*) FROM v_indice_detail WHERE indice = 0",
    "nb_indices_sans_capteur": "SELECT count(*) FROM v_indice_detail WHERE counter_id IS NULL AND indice IS NOT NULL",
}

SQL_EXPORT_INDICE = """
SELECT d.event_uid, d.begin_ts, d.counter_id, d.observe::float AS observe, d.attendu::float AS attendu,
       d.indice::float AS indice, d.nb_semaines_ref::int AS nb_semaines_ref, d.statut,
       e.title, v.name AS lieu, v.city
FROM v_indice_detail d JOIN events e USING (event_uid) JOIN venues v USING (venue_id)
ORDER BY d.begin_ts, d.event_uid, d.counter_id"""

SQL_EXPORT_EVENTS = """
SELECT e.event_uid, e.title, e.description, array_to_string(e.keywords, ', ') AS keywords, e.status,
       e.updated_at, v.name AS lieu, v.city, v.lat, v.lon,
       count(o.begin_ts) AS nb_occurrences, min(o.begin_ts) AS premiere_date, max(o.end_ts) AS derniere_date
FROM events e JOIN venues v USING (venue_id) LEFT JOIN event_occurrences o USING (event_uid)
GROUP BY e.event_uid, v.venue_id ORDER BY e.event_uid"""


def build_quarantine(raw_events: list[dict], rejected: list[dict]) -> list[dict]:
    """Rejets de validation avec l'événement brut complet (pour pouvoir les corriger) + doublons écartés."""
    out = []
    for raw in raw_events:
        _, reason = validate_and_clean(raw)
        if reason:
            out.append({"reason": reason, "uid": raw.get("uid"), "raw": raw})
    out += [r for r in rejected if str(r["reason"]).startswith("doublon")]
    return out


def run(cfg: Config) -> dict:
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    log_path = setup_logging(cfg, run_id)
    log.info("démarrage du run %s (jeu : %s)", run_id, cfg.jeu)
    t0 = time.perf_counter()
    etapes: dict[str, float] = {}

    def chrono(nom: str, debut: float) -> None:
        etapes[nom] = round(time.perf_counter() - debut, 2)
        log.info("étape %-12s terminée en %.2f s", nom, etapes[nom])

    # 1. COLLECTE (optionnelle) ----------------------------------------------------------------
    if cfg.collect:
        t = time.perf_counter()
        from collecte import openagenda_collector as oa
        asyncio.run(oa.main(oa.parse_args(["--out", str(cfg.events_file), "--start", cfg.collect_start,
                                           "--end", cfg.collect_end])))
        chrono("collecte", t)

    # 2. EXTRACTION + NETTOYAGE ------------------------------------------------------------------
    t = time.perf_counter()
    if not cfg.events_file.exists():
        raise FileNotFoundError(f"{cfg.events_file} absent : lancer avec --collect ou --events <fichier>")
    raw_events = load_jsonl(str(cfg.events_file))
    referentiel = json.loads(cfg.referentiel_file.read_text(encoding="utf-8"))
    res = clean_run(raw_events, referentiel)
    events, stats = res["events"], res["stats"]
    reasons = Counter(r["reason"] for r in res["rejected"])
    quarantine_path = cfg.quarantine_dir / f"evenements_{run_id}.jsonl"
    write_quarantine(build_quarantine(raw_events, res["rejected"]), quarantine_path)
    log.info("nettoyage : %s ; rejets %s -> %s", stats, dict(reasons), quarantine_path)
    chrono("nettoyage", t)

    # 3. CONTRÔLES BLOQUANTS avant chargement ----------------------------------------------------
    ctrl_events = check_events(stats, events, cfg.max_reject_rate, cfg.max_sans_geoloc)
    log.info("contrôles avant chargement : %s", ctrl_events["checks"])
    assert_quality(ctrl_events)

    # 4. CHARGEMENT + INDICE (une transaction : en cas d'échec, rien n'est gardé) ------------------
    if cfg.comptages_file:
        t = time.perf_counter()
        from chargement import load_comptages as lc
        lc.DSN = cfg.dsn
        df = pd.read_csv(cfg.comptages_file, sep=";")
        lc.load(df, {k: lc.guess(df, k) for k in lc.GUESS})
        chrono("comptages", t)

    t = time.perf_counter()
    with connect(cfg.dsn) as conn, conn.cursor() as cur:
        load_referentiel(cur, referentiel)
        if cfg.lovelo_stations_file and cfg.lovelo_stations_file.exists():
            stations = json.loads(cfg.lovelo_stations_file.read_text(encoding="utf-8"))
            cur.executemany("""INSERT INTO lovelo_stations VALUES (%s, %s, %s, %s, %s)
                               ON CONFLICT (station_id) DO UPDATE SET name = EXCLUDED.name, lat = EXCLUDED.lat,
                                 lon = EXCLUDED.lon, capacity = EXCLUDED.capacity""",
                            [(s["station_id"], s.get("name"), s.get("lat"), s.get("lon"), s.get("capacity"))
                             for s in stations])
        volumes_charges = load_events(cur, events)
        chrono("chargement", t)

        t = time.perf_counter()
        run_sql_file(cur, cfg.sql_dir / "fr_04_objets_pipeline.sql")      # v_pannes (Q4), mv (Q3)
        cur.execute("REFRESH MATERIALIZED VIEW mv_indice_horaire")
        run_sql_file(cur, cfg.sql_dir / "fr_03_indice.sql")               # R1 à R5
        mesures = {k: scalar(cur, q) for k, q in SQL_MESURES.items()}
        statuts = {r["statut"]: int(r["n"]) for r in query(
            cur, "SELECT statut, count(*) AS n FROM v_indice_detail GROUP BY statut ORDER BY n DESC")}
        top10 = query(cur, SQL_TOP10)
        couverture = query(cur, SQL_COUVERTURE)[0]
        indice_df = pd.DataFrame(query(cur, SQL_EXPORT_INDICE))
        events_df = pd.DataFrame(query(cur, SQL_EXPORT_EVENTS))
        volumes_base = {"heures_comptees": mesures["nb_heures_comptees"],
                        "compteurs": scalar(cur, "SELECT count(*) FROM counters"),
                        "stations_lovelo": scalar(cur, "SELECT count(*) FROM lovelo_stations")}
        chrono("indice_sql", t)

        # 5. CONTRÔLES BLOQUANTS avant publication (un échec annule aussi la transaction) ----------
        ctrl_db = check_database(mesures)
        log.info("contrôles avant publication : %s", ctrl_db["checks"])
        assert_quality(ctrl_db)
        conn.commit()

    # 6. EXPORTS + DATASET CARD + RAPPORT ----------------------------------------------------------
    t = time.perf_counter()
    reset_dir(cfg.out_dir)
    fichiers = {"indice": write_table(indice_df, cfg.out_dir / "indice.parquet").name,
                "evenements": write_table(events_df, cfg.out_dir / "evenements.parquet").name}
    report = {
        "run_id": run_id,
        "jeu_de_donnees": cfg.jeu,
        "volumes": {"evenements_bruts": stats["entree"], "evenements_charges": stats["sortie"],
                    "evenements_rejetes": stats["rejets"], "occurrences": volumes_charges["occurrences"],
                    "lieux": volumes_charges["lieux"], "lieux_rapproches_referentiel": stats["lieux_rapproches"],
                    "lignes_indice": int(len(indice_df)), **volumes_base},
        "fichiers": fichiers,
        "rejets_par_raison": dict(reasons),
        "quarantaine": str(quarantine_path.relative_to(RACINE)),
        "controles": {"avant_chargement": ctrl_events, "avant_publication": ctrl_db},
        "resultats": {"statuts_indice": statuts, "top10": top10, "couverture": couverture},
        "log": str(log_path.relative_to(RACINE)),
    }
    card = build_card(cfg, report, git_sha())
    (cfg.out_dir / "README.md").write_text(card, encoding="utf-8")
    chrono("exports", t)

    # 7. PUBLICATION -----------------------------------------------------------------------------
    if cfg.hub_repo:
        t = time.perf_counter()
        report["hub"] = {"repo": cfg.hub_repo, "tag": cfg.hub_tag,
                         "revision": push_to_hub(cfg.out_dir, cfg.hub_repo, cfg.hf_token, cfg.hub_tag,
                                                 f"run {run_id} : {len(indice_df):,} lignes d'indice"),
                         "url": f"https://huggingface.co/datasets/{cfg.hub_repo}"}
        chrono("publication", t)

    report["etapes_s"] = etapes
    report["duree_s"] = round(time.perf_counter() - t0, 1)
    text = json.dumps(report, indent=2, ensure_ascii=False, default=str)
    cfg.report_file.write_text(text, encoding="utf-8")
    (cfg.out_dir / "run_report.json").write_text(text, encoding="utf-8")
    log.info("run %s terminé en %.1f s — couverture : %s", run_id, report["duree_s"], couverture)
    return report


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description="Pipeline ETL du fil rouge")
    p.add_argument("--jeu", default="synthetique", choices=["synthetique", "reel", "api"])
    p.add_argument("--events", type=Path, help="JSONL des événements bruts (défaut : data/raw/evenements_bruts.jsonl)")
    p.add_argument("--collect", action="store_true", help="lancer le collecteur OpenAgenda avant le nettoyage")
    p.add_argument("--start", default="2025-01")
    p.add_argument("--end", default="2026-11")
    p.add_argument("--referentiel", type=Path)
    p.add_argument("--comptages", type=Path, help="CSV des comptages vélo à (re)charger")
    p.add_argument("--hub-repo")
    p.add_argument("--tag")
    a = p.parse_args(argv)
    kw = {k: v for k, v in {"jeu": a.jeu, "events_file": a.events, "collect": a.collect, "collect_start": a.start,
                            "collect_end": a.end, "referentiel_file": a.referentiel, "comptages_file": a.comptages,
                            "hub_repo": a.hub_repo, "hub_tag": a.tag}.items() if v is not None}
    try:
        run(Config(**kw))
    except Exception:
        log.exception("échec du pipeline")
        sys.exit(1)


if __name__ == "__main__":
    try:
        from dotenv import load_dotenv
        load_dotenv(RACINE / ".env")
    except ImportError:
        pass
    main()

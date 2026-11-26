"""LOAD — chargement IDEMPOTENT dans PostgreSQL, exports locaux et publication sur le Hub."""
from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

import pandas as pd

from transform.clean_events import CleanEvent, normalize_name

log = logging.getLogger(__name__)


def connect(dsn: str):
    import psycopg  # import tardif : les tests unitaires n'en ont pas besoin
    return psycopg.connect(dsn)


def load_referentiel(cur, referentiel: list[dict]) -> int:
    """Lieux du référentiel (coordonnées de référence) : upsert sur (nom normalisé, ville)."""
    rows = [(r["name"], normalize_name(r["name"]), r.get("address"), r.get("city"), r.get("lat"), r.get("lon"))
            for r in referentiel]
    cur.executemany(
        """INSERT INTO venues (name, name_norm, address, city, lat, lon, source)
           VALUES (%s, %s, %s, %s, %s, %s, 'referentiel')
           ON CONFLICT (name_norm, city) DO UPDATE
             SET name = EXCLUDED.name, address = EXCLUDED.address, lat = EXCLUDED.lat, lon = EXCLUDED.lon,
                 source = 'referentiel'""", rows)
    return len(rows)


def load_events(cur, events: list[CleanEvent]) -> dict:
    """Upsert des lieux non référencés, des événements ; occurrences REMPLACÉES (relancer = même état)."""
    venue_ids = {}
    for ev in events:
        key = (ev.venue_norm or "inconnu", ev.city)
        if key in venue_ids:
            continue
        cur.execute(
            """INSERT INTO venues (name, name_norm, city, lat, lon, source)
               VALUES (%s, %s, %s, %s, %s, 'openagenda')
               ON CONFLICT (name_norm, city) DO UPDATE
                 SET lat = COALESCE(venues.lat, EXCLUDED.lat), lon = COALESCE(venues.lon, EXCLUDED.lon)
               RETURNING venue_id""",
            (ev.venue_name or "(inconnu)", key[0], ev.city, ev.lat, ev.lon))
        venue_ids[key] = cur.fetchone()[0]
    cur.executemany(
        """INSERT INTO events (event_uid, title, description, keywords, venue_id, status, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (event_uid) DO UPDATE SET title = EXCLUDED.title, description = EXCLUDED.description,
             keywords = EXCLUDED.keywords, venue_id = EXCLUDED.venue_id, status = EXCLUDED.status,
             updated_at = EXCLUDED.updated_at, loaded_at = now()""",
        [(ev.uid, ev.title, ev.description, ev.keywords, venue_ids[(ev.venue_norm or "inconnu", ev.city)],
          ev.status, ev.updated_at) for ev in events])
    cur.execute("DELETE FROM event_occurrences WHERE event_uid = ANY(%s)", ([ev.uid for ev in events],))
    occ = [(ev.uid, b, e) for ev in events for b, e in ev.occurrences]
    cur.executemany("INSERT INTO event_occurrences (event_uid, begin_ts, end_ts) VALUES (%s, %s, %s)", occ)
    return {"lieux": len(venue_ids), "evenements": len(events), "occurrences": len(occ)}


def run_sql_file(cur, path: Path) -> None:
    """Exécute un fichier SQL (DDL, vues) d'un seul bloc."""
    cur.execute(path.read_text(encoding="utf-8"))


def reset_dir(path: Path) -> None:
    """Idempotence : relancer le pipeline remplace la sortie précédente au lieu de l'ajouter."""
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)


def write_table(df: pd.DataFrame, path: Path) -> Path:
    """Parquet (format publié sur le Hub) ; CSV si pyarrow n'est pas installable sur la machine."""
    try:
        df.to_parquet(path, index=False)
        return path
    except ImportError:
        csv = path.with_suffix(".csv")
        log.warning("pyarrow absent : %s écrit en CSV", csv.name)
        df.to_csv(csv, index=False)
        return csv


def write_quarantine(rejected: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rejected:
            f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")


def push_to_hub(out_dir: Path, repo_id: str, token: str | None, tag: str | None, commit_message: str) -> str:
    """Publie le dossier (Parquet + README.md = Dataset Card) puis pose un tag de version."""
    from huggingface_hub import HfApi

    api = HfApi(token=token)
    api.create_repo(repo_id, repo_type="dataset", exist_ok=True)
    api.upload_folder(folder_path=str(out_dir), repo_id=repo_id, repo_type="dataset",
                      commit_message=commit_message)
    if tag:
        api.create_tag(repo_id, tag=tag, repo_type="dataset", tag_message=commit_message, exist_ok=True)
    sha = api.dataset_info(repo_id).sha
    log.info("publié sur https://huggingface.co/datasets/%s (révision %s, tag %s)", repo_id, sha, tag)
    return sha

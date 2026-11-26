"""Fil rouge — SQUELETTE À COMPLÉTER pour le nettoyage des événements OpenAgenda (créneau fil rouge de la séance 5).

Entrée  : événements bruts collectés (JSONL, un événement OpenAgenda par ligne).
Sortie  : événements propres + occurrences + lieux normalisés ; lignes rejetées en quarantaine avec leur raison.

Règles à implémenter (les tests de tests/test_clean_events.py sont la spécification) :
  - rejet : uid manquant, titre vide, aucune date, toutes les dates incohérentes (fin < début)
  - dédoublonnage : même uid -> on garde la version la plus récente (updatedAt) ;
                    uids différents mais même titre normalisé + même lieu + même première date -> doublon
  - nettoyage : HTML retiré des descriptions, espaces normalisés, mots-clés en minuscules sans doublons
  - lieux : nom normalisé, rapprochement approximatif avec le référentiel des salles (même ville)
  - géolocalisation hors de l'emprise de la Métropole -> mise à NULL (pas un rejet), à géocoder via la BAN
"""
from __future__ import annotations

import difflib
import html
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone

TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")
PUNCT_RE = re.compile(r"[^a-z0-9 ]")
STOP_WORDS = {"le", "la", "les", "l", "de", "du", "des", "d", "salle", "espace", "the"}
# Emprise approximative de la Métropole Rouen Normandie
BBOX = {"lat": (49.20, 49.60), "lon": (0.70, 1.35)}
# Codes de statut OpenAgenda -> libellés internes.
# Doc développeur OpenAgenda (champ « status ») : 1 programmé, 2 reprogrammé (nouvelle date),
# 3 déplacé en ligne, 4 reporté (sans nouvelle date), 5 complet, 6 annulé.
# Le squelette du kit classait 4 en « complet » et 5 en « annulé » : corrigé (un événement complet a bien lieu).
STATUS = {1: "programme", 2: "reprogramme", 3: "en_ligne", 4: "reporte", 5: "complet", 6: "annule"}
# Sigles courants dans les saisies de lieux, développés avant le rapprochement
ALIASES = {"smac": "musiques actuelles"}   # Scène de Musiques Actuelles
DIGIT_ALPHA_RE = re.compile(r"(?<=[a-z])(?=[0-9])|(?<=[0-9])(?=[a-z])")


# ---------- utilitaires ----------
def text_fr(value) -> str | None:
    """Les champs OpenAgenda sont souvent multilingues : {'fr': '...', 'en': '...'}."""
    if value is None:
        return None
    if isinstance(value, dict):
        return value.get("fr") or next((v for v in value.values() if v), None)
    return str(value)


def clean_text(value) -> str:
    """Texte français, sans HTML, entités décodées, espaces normalisés ('' si absent)."""
    text = text_fr(value)
    if not text:
        return ""
    text = html.unescape(TAG_RE.sub(" ", text))      # une balise devient un espace (<br/>, <p>…)
    return SPACE_RE.sub(" ", text).strip()           # \s couvre aussi l'espace insécable (&nbsp;)


def normalize_name(name: str | None) -> str:
    """'Le 106 – Salle des Musiques Actuelles' -> '106 musiques actuelles'."""
    if not name:
        return ""
    text = unicodedata.normalize("NFKD", str(name).lower())
    text = "".join(c for c in text if not unicodedata.combining(c))   # retire les accents
    text = PUNCT_RE.sub(" ", text)                                     # ponctuation, tirets -> espace
    text = DIGIT_ALPHA_RE.sub(" ", text)                               # 'le106' -> 'le 106'
    return " ".join(w for w in text.split() if w not in STOP_WORDS)


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def in_bbox(lat, lon) -> bool:
    return (lat is not None and lon is not None
            and BBOX["lat"][0] <= lat <= BBOX["lat"][1] and BBOX["lon"][0] <= lon <= BBOX["lon"][1])


# ---------- structures ----------
@dataclass
class CleanEvent:
    uid: int
    title: str
    description: str
    keywords: list[str]
    status: str
    updated_at: datetime | None
    venue_name: str | None
    venue_norm: str
    city: str | None
    lat: float | None
    lon: float | None
    occurrences: list[tuple[datetime, datetime]] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)


# ---------- règles ----------
def validate_and_clean(raw: dict) -> tuple[CleanEvent | None, str | None]:
    """Renvoie (événement propre, None) ou (None, raison du rejet)."""
    # --- règles de rejet (ordre = ordre de gravité) ---
    uid = raw.get("uid")
    if uid in (None, ""):
        return None, "uid_manquant"
    title = clean_text(raw.get("title"))
    if not title:
        return None, "titre_vide"
    timings = raw.get("timings") or []
    if not timings:
        return None, "aucune_date"
    occurrences = set()
    for t in timings:
        begin, end = parse_ts((t or {}).get("begin")), parse_ts((t or {}).get("end"))
        if begin and end and end >= begin:                       # une date incohérente est ignorée
            occurrences.add((begin.astimezone(timezone.utc), end.astimezone(timezone.utc)))
    if not occurrences:
        return None, "dates_incoherentes"

    # --- nettoyage ---
    flags = []
    if len(occurrences) < len(timings):
        flags.append("dates_ignorees")
    kw = raw.get("keywords")
    kw = text_fr(kw) if isinstance(kw, dict) else kw
    if isinstance(kw, str):
        kw = [kw]
    keywords = sorted({k.strip().lower() for k in (kw or []) if isinstance(k, str) and k.strip()})

    loc = raw.get("location") or {}
    lat, lon = loc.get("latitude"), loc.get("longitude")
    try:
        lat, lon = (float(lat), float(lon)) if lat is not None and lon is not None else (None, None)
    except (TypeError, ValueError):
        lat, lon = None, None
    if not in_bbox(lat, lon):                                    # pas un rejet : à géocoder (BAN / référentiel)
        lat, lon = None, None
        flags.append("geoloc_absente_ou_hors_zone")
    venue_name = clean_text(loc.get("name")) or None
    city = clean_text(loc.get("city")) or None

    return CleanEvent(
        uid=int(uid), title=title, description=clean_text(raw.get("description")), keywords=keywords,
        status=STATUS.get(raw.get("status"), "inconnu"), updated_at=parse_ts(raw.get("updatedAt")),
        venue_name=venue_name, venue_norm=normalize_name(venue_name), city=city, lat=lat, lon=lon,
        occurrences=sorted(occurrences), flags=flags,
    ), None


def deduplicate(events: list[CleanEvent]) -> tuple[list[CleanEvent], list[dict]]:
    """Doublons par uid (garde le plus récent) puis doublons « métier » entre uids différents."""
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    # tri : le plus récent d'abord (à égalité, le plus petit uid) -> on garde la première version rencontrée
    ordered = sorted(events, key=lambda e: (-(e.updated_at or oldest).timestamp(), e.uid))
    kept, rejected, seen_uid, seen_key = [], [], set(), set()
    for ev in ordered:
        if ev.uid in seen_uid:
            rejected.append({"reason": "doublon_uid", "uid": ev.uid})
            continue
        seen_uid.add(ev.uid)
        key = (normalize_name(ev.title), ev.venue_norm, ev.occurrences[0][0])
        if key in seen_key:
            rejected.append({"reason": "doublon_metier", "uid": ev.uid})
            continue
        seen_key.add(key)
        kept.append(ev)
    kept.sort(key=lambda e: e.uid)
    return kept, rejected


def match_venue(venue_norm: str, city: str | None, referentiel: list[dict], seuil: float = 0.85) -> dict | None:
    """Rapprochement approximatif d'un lieu avec le référentiel (même ville si connue).

    Score = ratio difflib entre noms normalisés. Règle complémentaire : si tous les mots d'un nom
    figurent dans l'autre ('kindarena' / 'palais sports kindarena'), score fixé à 0.9.
    """
    if not venue_norm:
        return None
    city_n = normalize_name(city) if city else None
    venue_norm = " ".join(ALIASES.get(w, w) for w in venue_norm.split())
    words = set(venue_norm.split())
    best, best_score = None, 0.0
    for ref in referentiel:
        ref_city = normalize_name(ref.get("city")) if ref.get("city") else None
        if city_n and ref_city and city_n != ref_city:
            continue
        ref_norm = normalize_name(ref.get("name"))
        if not ref_norm:
            continue
        score = difflib.SequenceMatcher(None, venue_norm, ref_norm).ratio()
        ref_words = set(ref_norm.split())
        if score < 0.9 and (words <= ref_words or ref_words <= words):
            score = 0.9
        if score > best_score:
            best, best_score = ref, score
    return best if best_score >= seuil else None


def run(raw_events: list[dict], referentiel: list[dict]) -> dict:
    ok, rejected = [], []
    for raw in raw_events:
        ev, reason = validate_and_clean(raw)
        if reason:
            rejected.append({"reason": reason, "uid": raw.get("uid")})
        else:
            ok.append(ev)
    kept, dup = deduplicate(ok)
    rejected += dup
    matched = 0
    for ev in kept:
        ref = match_venue(ev.venue_norm, ev.city, referentiel)
        if ref:
            matched += 1
            ev.venue_name = ref["name"]
            ev.venue_norm = normalize_name(ref["name"])
            if ev.lat is None and in_bbox(ref.get("lat"), ref.get("lon")):
                ev.lat, ev.lon = ref["lat"], ref["lon"]
                ev.flags.append("geoloc_depuis_referentiel")
    return {"events": kept, "rejected": rejected,
            "stats": {"entree": len(raw_events), "sortie": len(kept), "rejets": len(rejected),
                      "lieux_rapproches": matched,
                      "sans_geoloc": sum(1 for e in kept if e.lat is None)}}


def load_jsonl(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def to_postgres(events: list[CleanEvent], dsn: str) -> None:
    """Chargement IDEMPOTENT : upsert des lieux et des événements, occurrences remplacées."""
    import psycopg
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        for ev in events:
            cur.execute(
                """INSERT INTO venues (name, name_norm, city, lat, lon, source)
                   VALUES (%s, %s, %s, %s, %s, 'openagenda')
                   ON CONFLICT (name_norm, city) DO UPDATE
                     SET lat = COALESCE(venues.lat, EXCLUDED.lat), lon = COALESCE(venues.lon, EXCLUDED.lon)
                   RETURNING venue_id""",
                (ev.venue_name or "(inconnu)", ev.venue_norm or "inconnu", ev.city, ev.lat, ev.lon))
            venue_id = cur.fetchone()[0]
            cur.execute(
                """INSERT INTO events (event_uid, title, description, keywords, venue_id, status, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (event_uid) DO UPDATE SET title = EXCLUDED.title, description = EXCLUDED.description,
                     keywords = EXCLUDED.keywords, venue_id = EXCLUDED.venue_id, status = EXCLUDED.status,
                     updated_at = EXCLUDED.updated_at, loaded_at = now()""",
                (ev.uid, ev.title, ev.description, ev.keywords, venue_id, ev.status, ev.updated_at))
            cur.execute("DELETE FROM event_occurrences WHERE event_uid = %s", (ev.uid,))
            cur.executemany("INSERT INTO event_occurrences VALUES (%s, %s, %s)",
                            [(ev.uid, b, e) for b, e in ev.occurrences])
        conn.commit()


if __name__ == "__main__":
    import argparse
    import os
    p = argparse.ArgumentParser()
    p.add_argument("events_jsonl")
    p.add_argument("--referentiel", help="JSON : liste de {name, city, lat, lon}")
    p.add_argument("--load", action="store_true")
    a = p.parse_args()
    ref = json.load(open(a.referentiel, encoding="utf-8")) if a.referentiel else []
    res = run(load_jsonl(a.events_jsonl), ref)
    print(json.dumps(res["stats"], indent=2, ensure_ascii=False))
    with open("quarantaine_evenements.jsonl", "w", encoding="utf-8") as f:
        for r in res["rejected"]:
            f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
    if a.load:
        to_postgres(res["events"], os.getenv("PG_DSN", "postgresql://etl:etl@localhost:5432/metropole"))

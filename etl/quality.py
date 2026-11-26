"""Contrôles qualité BLOQUANTS : si l'un échoue, le run s'arrête avant chargement ou publication."""
from __future__ import annotations


class QualityError(Exception):
    pass


def check_events(stats: dict, events: list, max_reject_rate: float, max_sans_geoloc: float) -> dict:
    """Contrôles sur les événements nettoyés, AVANT le chargement en base."""
    n_in, n_out = stats["entree"], stats["sortie"]
    uids = [e.uid for e in events]
    checks = {
        "au_moins_un_evenement": n_out > 0,
        "taux_rejet_ok": (stats["rejets"] / n_in if n_in else 1.0) <= max_reject_rate,
        "uid_unique": len(uids) == len(set(uids)),
        "occurrences_coherentes": all(e.occurrences and all(f >= d for d, f in e.occurrences) for e in events),
        "titres_non_vides": all(e.title for e in events),
        "geoloc_suffisante": (stats["sans_geoloc"] / n_out if n_out else 1.0) <= max_sans_geoloc,
    }
    return {"checks": checks, "passed": all(checks.values()),
            "taux_rejet": round(stats["rejets"] / n_in, 4) if n_in else None}


def check_database(m: dict) -> dict:
    """Contrôles sur la base APRÈS calcul de l'indice, AVANT publication. `m` = mesures SQL."""
    checks = {
        "comptages_presents": m["nb_heures_comptees"] > 0,
        "aucun_passage_negatif": m["nb_passages_negatifs"] == 0,
        "zone_calculee": m["nb_lignes_event_zone"] > 0,
        "indice_jamais_zero": m["nb_indices_zero"] == 0,
        "indice_null_sans_capteur": m["nb_indices_sans_capteur"] == 0,
        "au_moins_un_indice": m["nb_indices"] > 0,
    }
    return {"checks": checks, "passed": all(checks.values())}


def assert_quality(*reports: dict) -> None:
    failed = [k for r in reports for k, v in r["checks"].items() if not v]
    if failed:
        raise QualityError(f"contrôles qualité bloquants en échec : {failed}")

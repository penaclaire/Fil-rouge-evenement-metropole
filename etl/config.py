"""Configuration du pipeline fil rouge (chemins relatifs au dossier du projet)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent          # dossier du projet (fil_rouge/)
REFERENTIELS = RACINE / "data" / "referentiels"          # copiés depuis secours/<jeu>/ du kit


@dataclass(frozen=True)
class Config:
    jeu: str = "synthetique"                              # 'synthetique' | 'reel' | 'api' (écrit dans la card)
    events_file: Path = RACINE / "data" / "raw" / "evenements_bruts.jsonl"
    referentiel_file: Path = REFERENTIELS / "referentiel_lieux.json"
    lovelo_stations_file: Path | None = REFERENTIELS / "lovelo_stations.json"
    comptages_file: Path | None = None                    # si fourni : (re)chargement des comptages vélo
    collect: bool = False                                 # lancer le collecteur OpenAgenda avant
    collect_start: str = "2025-01"
    collect_end: str = "2026-11"
    sql_dir: Path = RACINE / "sql"
    out_dir: Path = RACINE / "data" / "processed"
    quarantine_dir: Path = RACINE / "data" / "quarantine"
    log_dir: Path = RACINE / "logs"
    report_file: Path = RACINE / "run_report.json"
    dsn: str = field(default_factory=lambda: os.getenv("PG_DSN", "postgresql://etl:etl@localhost:5432/metropole"))
    # seuils des contrôles BLOQUANTS
    max_reject_rate: float = 0.10                         # part maximale d'événements rejetés
    max_sans_geoloc: float = 0.05                         # part maximale d'événements gardés sans coordonnées
    hub_repo: str | None = None                           # ex. "mon-user/metropole-evenements-indice"
    hub_tag: str | None = None                            # ex. "v1.0"
    hf_token: str | None = field(default_factory=lambda: os.getenv("HF_TOKEN"))

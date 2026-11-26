"""Génération automatique de la Dataset Card (métadonnées YAML + documentation Markdown)."""
from __future__ import annotations

from datetime import datetime, timezone

import yaml

JEUX = {
    "synthetique": "jeu de SECOURS SYNTHÉTIQUE du kit (données fictives, même forme et mêmes défauts que les "
                   "sources réelles) : les valeurs de l'indice n'ont pas de sens réel",
    "reel": "photographie des sources réelles préparée par l'intervenante (secours/reel)",
    "api": "API réelles (OpenAgenda, portail open data de la Métropole)",
}


def size_category(n: int) -> str:
    for limit, label in [(1_000, "n<1K"), (10_000, "1K<n<10K"), (100_000, "10K<n<100K"),
                         (1_000_000, "100K<n<1M")]:
        if n < limit:
            return label
    return "1M<n<10M"


def build_card(cfg, report: dict, git_sha: str | None = None) -> str:
    meta = {
        "language": ["fr"],
        "license": "other",
        "pretty_name": "Événements de la Métropole Rouen Normandie et indice de surfréquentation vélo",
        "size_categories": [size_category(report["volumes"]["lignes_indice"])],
        "tags": ["open-data", "rouen", "mobilite", "velo", "evenements", "etl", "ynov-m1iadata"],
        "configs": [
            {"config_name": "indice", "data_files": report["fichiers"]["indice"], "default": True},
            {"config_name": "evenements", "data_files": report["fichiers"]["evenements"]},
        ],
    }
    v, c = report["volumes"], report["resultats"]["couverture"]
    rejets = "\n".join(f"| {k} | {n:,} |" for k, n in sorted(report["rejets_par_raison"].items(),
                                                              key=lambda x: -x[1])) or "| — | 0 |"
    statuts = "\n".join(f"| {k} | {n:,} |" for k, n in report["resultats"]["statuts_indice"].items())
    top = "\n".join(f"| {t['rang']} | {t['title']} | {t['lieu']} | {t['indice_moyen']} | {t['nb_mesures']} |"
                    for t in report["resultats"]["top10"])
    checks = "\n".join(f"- [{'x' if ok else ' '}] {k}" for r in report["controles"].values()
                       for k, ok in r["checks"].items())
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    body = f"""
# Événements de la Métropole Rouen Normandie et indice de surfréquentation vélo

Jeu produit par le pipeline du projet fil rouge « Les événements font-ils bouger la Métropole ? »
(module Données & pipelines SQL, M1IADATA, Ynov). Généré automatiquement le {now}, run `{report['run_id']}`.

> **Données utilisées : {JEUX.get(cfg.jeu, cfg.jeu)}.**

## Question
Pour chaque occurrence d'événement, l'**indice de surfréquentation** = passages vélo observés près du lieu
pendant l'événement ÷ passages habituels sur le même créneau.

## Méthode
1. **Zone** : compteurs vélo à moins de 800 m du lieu, stations Lovélo à moins de 500 m (distance haversine).
2. **Fenêtre** : de 1 h avant le début à 1 h après la fin de l'occurrence.
3. **Référence** : même créneau (heure de Paris), même jour de semaine, 4 semaines précédentes, en excluant
   les semaines où un autre événement a lieu dans la zone, où le compteur est en panne (≥ 24 h à 0) ou
   où une heure manque.
4. **Indice** = observé / moyenne des références valides. **NULL** (jamais 0) si aucun compteur, aucune
   observation valide, aucune référence valide ou référence nulle.

## Contenu
| Fichier | Lignes | Description |
|---|---|---|
| `{report['fichiers']['indice']}` | {v['lignes_indice']:,} | une ligne par (occurrence, compteur) : observé, attendu, indice, statut |
| `{report['fichiers']['evenements']}` | {v['evenements_charges']:,} | événements nettoyés, lieu rapproché, nombre d'occurrences |

Champs de `indice` : `event_uid`, `begin_ts` (UTC), `counter_id`, `observe` (passages sur la fenêtre),
`attendu` (moyenne des références), `indice`, `nb_semaines_ref` (0 à 4), `statut`, `title`, `lieu`, `city`.

## Traitements et qualité
- Collecte OpenAgenda asynchrone (fenêtres mensuelles en parallèle, curseur, retries, reprise).
- Nettoyage : HTML retiré, espaces et mots-clés normalisés, dates converties en UTC, géolocalisation hors
  Métropole mise à NULL puis complétée par le référentiel des lieux, rapprochement approximatif des noms de lieux.
- Dédoublonnage : même uid (version la plus récente gardée) puis même événement saisi sous deux uid.
- Comptages : valeurs vides ou négatives rejetées, plusieurs lignes d'une même heure sommées.

Événements en entrée : {v['evenements_bruts']:,} — gardés : {v['evenements_charges']:,} — occurrences : {v['occurrences']:,}.

### Rejets (quarantaine)
| Raison | Événements |
|---|---|
{rejets}

### Contrôles bloquants
{checks}

## Résultats
**Couverture** : {c['pct_sans_compteur']} % des événements (non annulés) n'ont **aucun compteur à moins de
800 m** ; {c['pct_sans_indice_calculable']} % n'ont aucun indice calculable.

| Statut des lignes de l'indice | Lignes |
|---|---|
{statuts}

Top 10 des événements par indice moyen (au moins 3 mesures) :

| Rang | Événement | Lieu | Indice moyen | Mesures |
|---|---|---|---|---|
{top}

## Limites : ce que l'indice mesure et ne mesure pas
- **Ce n'est pas un taux d'usage** (part des participants venus à vélo) : la fréquentation des événements
  et les validations de titres de transport ne sont pas en open data.
- Un compteur mesure un **flux de passage**, pas une destination : un indice élevé signale un trafic vélo
  inhabituel près du lieu, sans prouver que les cyclistes vont à l'événement.
- **Couverture partielle** : {c['pct_sans_compteur']} % des événements n'ont aucun compteur proche ; l'indice
  ne dit rien d'eux (NULL, pas 0).
- **Références rares dans les zones très animées** : la règle « hors autres événements » écarte beaucoup
  de semaines (expositions quotidiennes, salles voisines) ; un indice fondé sur 1 seule semaine
  (`nb_semaines_ref` = 1) est fragile.
- **Facteurs non contrôlés** : météo, vacances scolaires, travaux, grèves. Le jour de semaine et l'heure sont
  contrôlés par la méthode, pas la saison au-delà de 4 semaines.
- Lovélo : le flux GBFS est temps réel ; sans historique collecté avant les événements, l'indicateur R5
  n'est pas calculable.

## Reproductibilité
Code du pipeline : révision `{git_sha or 'non renseignée'}`. Commande : `python -m etl.run` (voir le README du dépôt).
"""
    return "---\n" + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True) + "---\n" + body

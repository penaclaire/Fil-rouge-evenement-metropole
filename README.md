# Fil rouge — « Les événements font-ils bouger la Métropole ? »

Module Données & pipelines SQL (M1IADATA), Ynov Rouen — rendu de groupe.

**Groupe** : *3* — **Pena Claire Beanquinche** : *Jean-Claude MESSAN*
**Dataset publié** : *https://huggingface.co/datasets/ClairePena/metropole-evenements-indice (tag v1.0)*

> **Jeu de données utilisé : jeu de secours SYNTHÉTIQUE du kit** (`secours/synthetique/`, données fictives
> avec la même forme et les mêmes défauts que les sources réelles). Nous n'avions pas le jeu réel
> (clé USB). Les valeurs de l'indice n'ont donc pas de sens réel ; la méthode et le pipeline, si.

## Question

Pour chaque occurrence d'événement, un **indice de surfréquentation** = passages vélo observés près du lieu
pendant l'événement ÷ passages habituels sur le même créneau. Ce n'est **pas** un taux d'usage (part des
participants venus à vélo) : la fréquentation des événements et les validations de transport ne sont pas
en open data.

## Architecture

```
 OpenAgenda (API)        Comptages vélo (portail)     Référentiel lieux + stations Lovélo
        │                          │                              │
 collecte/openagenda_collector.py  chargement/load_comptages.py   data/referentiels/*.json
 (asyncio, fenêtres mensuelles,    (profilage, rejets, somme      │
  curseur, retries, reprise)        par heure, upsert)            │
        │ data/raw/*.jsonl          │                             │
        ▼                           ▼                             ▼
 transform/clean_events.py ──► etl/run.py (orchestration) ──────────────────────────────┐
 (validation, nettoyage,        1. nettoyage + quarantaine (data/quarantine/)           │
  dédoublonnage, lieux)         2. contrôles bloquants AVANT chargement                 │
                                3. chargement PostgreSQL (une transaction, idempotent)  │
                                4. SQL : v_pannes (Q4), mv_indice_horaire (Q3), R1 à R5 │
                                5. contrôles bloquants AVANT publication                │
                                6. Parquet + Dataset Card + run_report.json             │
                                7. publication Hub + tag de version                     │
                                                                                        ▼
                                             PostgreSQL 17 (Docker)  ──►  HuggingFace Hub
```

| Dossier | Contenu |
|---|---|
| `collecte/` | collecteur OpenAgenda asynchrone ; collecteur Lovélo (fourni, option) |
| `chargement/` | chargement des comptages vélo (fourni) |
| `transform/` | nettoyage des événements |
| `etl/` | orchestration, quarantaine, contrôles qualité, Dataset Card, publication |
| `sql/` | `fr_01` schéma, `fr_02` Q1-Q4, `fr_03` indice R1-R5, `fr_04` objets rejoués par le pipeline |
| `tests/` | tests fournis + 7 tests du groupe |
| `docs/` | `profilage.md` (anomalies et règles), `optimisation.md` (EXPLAIN avant/après) |
| `run_report.json` | volumes, rejets par raison, contrôles, résultats et durées du dernier run |

## Installation (Windows PowerShell, depuis le dossier du kit)

```powershell
docker compose up -d                                              # PostgreSQL 17
docker compose exec postgres psql -U etl -d reviews -c "CREATE DATABASE metropole;"
Get-Content fil_rouge/sql/fr_01_schema.sql | docker compose exec -T postgres psql -U etl -d metropole

cd fil_rouge
pip install -r requirements.txt
Copy-Item .env.example .env                                       # puis compléter .env (jamais commité)
```

## Exécution

```powershell
# 1. API de secours (dans un 2e terminal, à laisser tourner) — depuis le dossier du kit
python secours/serveur_api_local.py

# 2. Comptages vélo (une fois, ou --comptages dans la commande du pipeline)
python chargement/load_comptages.py --file ../secours/synthetique/eco-counter-data.csv

# 3. Pipeline complet : collecte + nettoyage + chargement + indice + exports
$env:OA_API="http://localhost:8765/openagenda/v2"; $env:OA_KEY="secours"
python -m etl.run --collect

# 4. Tests
python -m pytest -q

# 5. Publication sur le Hub (HF_TOKEN dans .env)
python -m etl.run --hub-repo <utilisateur>/metropole-evenements-indice --tag v1.0
```

Simuler des pannes d'API pour montrer les retries : `python secours/serveur_api_local.py --taux-429 0.1 --taux-503 0.05`.
Relancer la collecte ne recollecte que les mois manquants (`data/raw/evenements_bruts.jsonl.state.json`).

Les requêtes de rendu se lancent aussi à la main (DBeaver, base `metropole`) : `sql/fr_02_requetes_metier.sql`
puis `sql/fr_03_indice.sql`.

## Choix argumentés

| Choix | Raison |
|---|---|
| PostgreSQL seul, pas de Spark | ≈ 200 000 heures de comptage et 9 000 dates d'événements : tout tient en mémoire, une base relationnelle suffit et permet les contraintes (clés, `CHECK`) |
| Collecte asynchrone par fenêtres mensuelles | la pagination par curseur est séquentielle ; découper la période permet de paralléliser (23 fenêtres, 4 requêtes simultanées) |
| Retries avec backoff + `Retry-After` | une API publique renvoie des 429/503 ; testé avec l'API de secours en mode panne (10 % de 429, 5 % de 503) |
| Quarantaine plutôt qu'arrêt | une ligne invalide ne bloque pas le run ; elle est gardée avec sa raison pour être corrigée |
| Contrôles bloquants à deux moments | avant chargement (taux de rejet, unicité, dates) et avant publication (indice jamais 0, comptages présents) ; un échec annule la transaction |
| Auto-jointure (Q2) plutôt que `LAG(…, 168)` | `LAG` suppose une série sans trou ; il manque 85 h par compteur |
| Vue matérialisée (Q3) | lecture ≈ 50 × plus rapide ; le calcul est fait une fois par run (`docs/optimisation.md`) |
| Décalage de 7 jours en heure de Paris | « même heure » doit rester vraie aux changements d'heure |
| Indice NULL, jamais 0 | sans capteur, sans référence ou en panne, on ne sait pas : 0 voudrait dire « personne » |

## Résultats (jeu synthétique, dernier run)

- 2 890 événements gardés sur 3 095 collectés (6,6 % de rejets), 8 487 occurrences, 15 lieux.
- **Couverture** : 33,6 % des événements non annulés n'ont aucun compteur à moins de 800 m ;
  59,1 % n'ont aucun indice calculable (pas de compteur, ou pas de semaine de référence sans autre événement).
- Top 10 et détail : `data/processed/README.md` (Dataset Card) et `run_report.json`.

## Limites

- L'indice mesure un **flux de vélos près du lieu**, pas des participants : il ne prouve pas que les
  cyclistes vont à l'événement.
- Zones très animées (expositions quotidiennes, salles voisines) : peu de semaines de référence « propres » ;
  un indice calculé sur une seule semaine (`nb_semaines_ref = 1`) est fragile.
- Météo, vacances, travaux, grèves ne sont pas contrôlés.
- Lovélo : flux temps réel uniquement ; sans historique collecté avant les événements, R5 n'est pas calculable.

## Usage déclaré de l'IA

Nous avons utilisé l'assistant Claude (Anthropic) pour : compléter le nettoyage (`transform/clean_events.py`),
le collecteur asynchrone, les requêtes Q2 à Q4 et R1 à R5, l'orchestration `etl/`, les tests ajoutés et une
première version de la documentation. Chaque membre du groupe a relu, exécuté et doit pouvoir expliquer
l'ensemble du code.

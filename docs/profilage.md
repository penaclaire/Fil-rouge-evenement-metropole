# Profilage des sources — fiche d'anomalies

Jeu utilisé : **synthétique** du kit (`secours/synthetique/`, graine 2026, période 2025-01-01 → 2026-10-31).
Les données sont fictives : les chiffres ci-dessous décrivent ce jeu, pas la réalité de la Métropole.

Commande de profilage :

```bash
python fil_rouge/chargement/load_comptages.py --profile --file secours/synthetique/eco-counter-data.csv
```

## Source 1 — Comptages vélo horaires (`eco-counter-data`)

**Volume** : 191 712 lignes, 6 colonnes, 12 compteurs, 16 056 heures possibles par compteur.

| Colonne source | Type lu | Colonne cible | Remarque |
|---|---|---|---|
| `id_compteur` | texte | `counter_id` | 12 valeurs (CPT-001 à CPT-012) |
| `nom_compteur` | texte | `name` | 1 nom par compteur |
| `date` | texte ISO 8601 | `ts` | toutes en UTC (`+00:00`), toutes à l'heure pile |
| `comptage` | décimal (float) | `passages` | devrait être un entier ≥ 0 |
| `latitude` / `longitude` | décimal | `lat` / `lon` | 1 position fixe par compteur |

### Anomalies constatées et règle appliquée

| # | Anomalie | Ampleur | Règle | Type |
|---|---|---|---|---|
| 1 | Comptage manquant (vide) | 24 lignes (2 par compteur) | Ligne rejetée au chargement | Rejet |
| 2 | Comptage négatif (`-1`, code d'erreur capteur) | 36 lignes (3 par compteur) | Ligne rejetée (`passages < 0`) + contrainte `CHECK (passages >= 0)` en base | Rejet |
| 3 | Comptage stocké en décimal (`2.0`) | toute la colonne | Converti en entier au chargement | Correction |
| 4 | Heures absentes de la série | 80 heures par compteur (960 au total) | Pas d'invention de valeur : l'heure reste absente (NULL dans le calendrier Q1) et est exclue de l'indice | Signalement |
| 5 | Longues séries à 0 passage (panne probable) | jusqu'à 169 h consécutives (CPT-001) ; 9 compteurs sur 12 ont une série ≥ 24 h | Détectées par Q4 (« gaps and islands », ≥ 24 h à 0) et exclues du calcul de l'indice | Signalement + exclusion |
| 6 | Pics très élevés (jusqu'à 481 passages/h, surtout 17 h-19 h) | quelques dizaines d'heures, surtout CPT-001 et CPT-007 | **Conservés** : ce sont probablement les effets des événements que l'on cherche à mesurer | Signalement |
| 7 | Plusieurs lignes possibles pour la même heure (un sens de circulation par ligne dans le jeu réel) | 0 doublon dans ce jeu | Somme par (compteur, heure) ; chargement idempotent (`ON CONFLICT DO UPDATE`) | Correction |
| 8 | Fuseau horaire | toutes les dates en UTC | Stockage en `TIMESTAMPTZ` ; affichage et créneaux « même jour/même heure » à calculer en heure de Paris | Correction |

## Source 2 — Événements OpenAgenda (`evenements_bruts.jsonl`)

*À compléter à l'étape suivante.*

## Source 3 — Référentiel des lieux (`referentiel_lieux.json`)

*À compléter à l'étape suivante.*

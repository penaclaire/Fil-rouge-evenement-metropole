# Profilage des sources - fiche d'anomalies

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

## Source 2 — Événements OpenAgenda (`evenements_bruts.jsonl`, collectés par `collecte/openagenda_collector.py`)

**Volume** : 3 135 événements bruts dans le jeu de secours, 9 029 dates (`timings`) ; 3 095 récupérés par
le collecteur (les 40 autres n'ont aucune date dans la période : l'API filtre sur les dates).
Règles implémentées dans `transform/clean_events.py`, vérifiées par `tests/`.

| # | Anomalie | Ampleur (fichier brut) | Règle | Type |
|---|---|---|---|---|
| 1 | Titre vide ou réduit à du HTML (`"  <br/> "`) | 20 | Rejet `titre_vide` -> quarantaine | Rejet |
| 2 | Aucune date (`timings` vide) | 39 | Rejet `aucune_date` | Rejet |
| 3 | Dates incohérentes (fin avant début) | 55 | Rejet `dates_incoherentes` si TOUTES les dates le sont ; sinon la date fautive est ignorée (flag `dates_ignorees`) | Rejet / correction |
| 4 | Même uid présent plusieurs fois (mises à jour) | 75 lignes en trop | On garde la version au `updatedAt` le plus récent ; les autres -> `doublon_uid` | Rejet |
| 5 | Même événement saisi sous deux uid (même titre normalisé, même lieu, même 1re date) | 58 | On garde la version la plus récente -> `doublon_metier` | Rejet |
| 6 | HTML et entités dans les descriptions (`<p>`, `&amp;`, `&nbsp;`) | 1 570 descriptions avec balises | Balises retirées, entités décodées, espaces normalisés | Correction |
| 7 | Description absente | 758 | Gardée vide (`""`), pas un rejet | Signalement |
| 8 | Champs multilingues (`{"fr": …, "en": …}`) | 604 titres | Lecture du français, sinon première langue disponible | Correction |
| 9 | Mots-clés en casse mixte, espaces, doublons (`"Jazz"`, `"jazz "`) | 1 805 événements | Minuscules, espaces retirés, sans doublon, triés | Correction |
| 10 | Géolocalisation absente | 158 | Pas un rejet : coordonnées reprises du référentiel des lieux après rapprochement | Correction |
| 11 | Géolocalisation hors Métropole (ex. Paris) | 63 | Mise à NULL (flag `geoloc_absente_ou_hors_zone`) puis reprise du référentiel | Correction |
| 12 | Même lieu écrit de 22 façons (`Le106`, `le 106 - SMAC`, `KINDARENA`, `Palais des sports Kindarena`, `Opéra de Rouen - Théâtre des Arts`…) | 22 graphies pour 15 lieux | Nom normalisé (minuscules, sans accents ni mots vides) puis rapprochement approximatif (difflib ≥ 0,85, inclusion de mots, sigle SMAC développé), même ville | Correction |
| 13 | Codes de statut numériques ; le squelette confondait « complet » (5) et « annulé » (6) | 294 « complet », 302 « annulé » | Table de correspondance corrigée d'après la doc OpenAgenda ; les annulés n'ont pas d'indice | Correction |
| 14 | Dates avec décalage horaire (`+01:00`) | 9 029 | Converties en UTC (`TIMESTAMPTZ`). Dans le jeu synthétique, le décalage est `+01:00` toute l'année (simplification du générateur) | Correction |
| 15 | Événement sur plusieurs dates | 362 événements | Une ligne par occurrence (`event_occurrences`), dates répétées dédoublonnées | Correction |

**Résultat du nettoyage** : 3 095 en entrée, **2 890 gardés**, 205 rejetés (6,6 %) ; 100 % des lieux
rapprochés du référentiel, 0 événement sans coordonnées.

## Source 3 — Référentiel des lieux (`referentiel_lieux.json`) et stations Lovélo (`lovelo_stations.json`)

| # | Constat | Règle |
|---|---|---|
| 1 | 15 lieux, noms « officiels », ville et coordonnées renseignées | Chargés en premier dans `venues` (source `referentiel`) : leurs coordonnées priment sur celles saisies dans l'agenda |
| 2 | Pas d'adresse dans le référentiel du jeu de secours | Colonne `address` laissée NULL ; à compléter par la Base Adresse Nationale avec le jeu réel |
| 3 | 12 stations Lovélo avec capacité ; aucun historique de disponibilité (flux temps réel) | Stations utilisées pour la zone (R1) ; l'indicateur Lovélo (R5) n'est pas calculable sans collecte préalable |
| 4 | 5 lieux sur 15 sans compteur vélo à moins de 800 m (Canteleu, Saint-Étienne-du-Rouvray, Grand-Quevilly, Parc des Expositions) | Indice NULL pour leurs événements ; mesuré par la couverture (R4) |

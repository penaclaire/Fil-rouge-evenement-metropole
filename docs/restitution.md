# Restitution du 27/11 — trame (10 min + 5 min de questions)

## 1. Architecture et choix d'outils (2 min 30)
- Schéma du README : collecte → nettoyage → quarantaine → contrôles → PostgreSQL → indice SQL → Hub.
- Volume réel : ≈ 200 000 heures de comptage, ≈ 9 000 dates d'événements → PostgreSQL suffit, pas de Spark.
- Asynchrone pour la collecte (attente réseau), SQL pour les calculs (jointures, fenêtres).

## 2. Démo (3 min)
Préparer AVANT : Docker lancé, API de secours lancée, base chargée une première fois.
```powershell
python secours/serveur_api_local.py --taux-429 0.1 --taux-503 0.05     # 2e terminal (dossier du kit)
cd fil_rouge
python -m etl.run --collect        # montrer : retries dans les logs, étapes chronométrées, contrôles
python -m pytest -q                # 21 tests au vert
```
Montrer ensuite : `data/quarantine/evenements_<run>.jsonl` (une ligne rejetée + sa raison),
`run_report.json` (volumes, rejets par raison, contrôles), la Dataset Card sur le Hub.

## 3. Résultats (2 min 30)
- Top 10 des événements par indice moyen (R3, `RANK()`).
- Couverture (R4) : 33,6 % des événements sans compteur à 800 m ; 59,1 % sans indice calculable.
- Rappeler : jeu synthétique, les valeurs n'ont pas de sens réel.

## 4. Limites (2 min)
- Pas un taux d'usage ; un flux près du lieu, pas une destination.
- Références rares dans les zones animées ; météo et vacances non contrôlées.
- Lovélo : pas d'historique.

## Questions probables (chaque membre doit pouvoir répondre)
| Question | Réponse courte |
|---|---|
| Pourquoi pas `LAG(passages, 168)` ? | Il manque des heures : le décalage de 168 lignes ne tombe plus sur la même heure. |
| Pourquoi `r.ts = c.ts - k × 7 j` et pas `IN (…)` ? | L'égalité permet une jointure par hachage sur (compteur, heure) ; avec `IN`, PostgreSQL joint sur le compteur seul puis filtre (milliards de comparaisons). |
| Comment parallélisez-vous une pagination par curseur ? | En découpant la période en fenêtres mensuelles, chacune avec son curseur, lancées en parallèle (TaskGroup + Semaphore). |
| Que se passe-t-il si l'API tombe au milieu ? | Retries avec backoff ; une fenêtre en échec est reprise au lancement suivant (fichier `.state.json`). |
| Pourquoi l'indice est NULL et pas 0 ? | 0 voudrait dire « aucun passage » ; NULL dit « on ne sait pas » (pas de capteur, panne, pas de référence). |
| Comment détectez-vous une panne ? | Gaps and islands (Q4) : au moins 24 h consécutives à 0 sur un compteur habituellement actif. |
| Le pipeline est-il idempotent ? | Oui : upserts, occurrences remplacées, zone recalculée, sorties réécrites ; relancer donne le même état. |
| Quel gain pour l'optimisation ? | Vue matérialisée : ≈ 50 × plus rapide en lecture, payée par un rafraîchissement d'environ 3 s par run. |

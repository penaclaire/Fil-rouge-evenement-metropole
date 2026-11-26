# Q3 — Optimisation de Q2 (EXPLAIN ANALYZE, BUFFERS)

> **Environnement de mesure** : notre Docker du kit (PostgreSQL 17, `work_mem` = 32 MB), jeu synthétique
> (191 652 heures, 12 compteurs), plans copiés depuis DBeaver le 26/11/2026.

## Requête mesurée

Q2 : pour chaque compteur et chaque heure, passages observés ÷ moyenne des 4 mêmes créneaux des
4 semaines précédentes (auto-jointure sur `ts - k × 7 jours` calculé en heure de Paris, k = 1..4).

## Diagnostic du plan « avant »

| Constat dans le plan | Conséquence |
|---|---|
| 2 `Parallel Seq Scan` complets de `counts_hourly` + `Parallel Hash Left Join` sur (counter_id, ts) | 766 608 lignes jointes (383 304 × 2 processus) : 191 652 heures × 4 semaines, à chaque exécution |
| La jointure seule prend ≈ 750 ms sur les 1 171 ms | c'est le cœur du coût |
| `HashAggregate` : **19 165 groupes estimés pour 191 652 réels** | estimation 10 × trop basse ; ici l'agrégat tient en mémoire (40 MB, `Batches: 1`) grâce au `work_mem` de 32 MB du Docker — avec le `work_mem` par défaut (4 MB), il débordait sur disque en test |
| Résultat identique entre deux chargements | le même calcul est refait à chaque lecture pour rien |

Le premier piège avait déjà été évité en séance 2 : écrite avec `r.ts IN (c.ts - 7 j, c.ts - 14 j, …)`, la
jointure ne se fait que sur `counter_id` puis filtre (≈ 16 000² comparaisons par compteur) : en test, elle
n'était pas terminée au bout de 2 minutes. La forme « égalité » `r.ts = c.ts - k × 7 jours` laisse PostgreSQL
hacher sur la clé complète (voir `Hash Cond` dans le plan).

## Optimisation retenue : vue matérialisée

```sql
CREATE MATERIALIZED VIEW mv_indice_horaire AS <Q2>;
CREATE UNIQUE INDEX mv_indice_horaire_pk ON mv_indice_horaire (counter_id, ts);
-- après chaque chargement (le pipeline le fait) :
REFRESH MATERIALIZED VIEW CONCURRENTLY mv_indice_horaire;
```

Pourquoi ce choix plutôt qu'un autre :
- **Index** : la clé primaire (counter_id, ts) existe déjà ; Q2 lit toute la table, un index ne change rien.
- **Partitionnement par mois** : utile quand la table fera des centaines de millions de lignes et qu'on
  filtrera par période ; à 191 652 lignes, il ajoute de la complexité sans gain.
- **Vue matérialisée** : les comptages ne changent qu'au chargement (une fois par run). On paie le calcul
  une fois, toutes les lectures (Q2, tableaux de bord, contrôles) deviennent des lectures simples.
  L'index unique permet le `REFRESH … CONCURRENTLY` (lectures possibles pendant le rafraîchissement).

## Résultats

| Mesure | Avant (Q2 à la volée) | Après (vue matérialisée) | Gain |
|---|---|---|---|
| Lecture complète (191 652 lignes) | **1 171 ms** | **16,2 ms** | **≈ 72 ×** |
| Blocs lus | 4 890 (tous en mémoire) | 1 600 (tous en mémoire) | ≈ 3 × moins |
| Mémoire de l'agrégat | 40 MB | aucune (simple lecture) | |
| Coût payé une fois par run | — | `REFRESH` de la vue dans le pipeline (inclus dans l'étape `indice_sql`) | |

Contrepartie : la vue est **une photo** ; si on charge des comptages sans la rafraîchir, elle est
périmée. C'est pourquoi le rafraîchissement est une étape du pipeline (`etl/run.py`), juste après le
chargement.

## Plan AVANT (Docker, PostgreSQL 17)

```
Finalize HashAggregate  (cost=28307.26..28786.38 rows=19165 width=92) (actual time=1047.482..1161.802 rows=191652 loops=1)
  Group Key: c.counter_id, c.ts
  Batches: 1  Memory Usage: 40977kB
  Buffers: shared hit=4890
  ->  Gather  (cost=26007.46..28115.61 rows=19165 width=60) (actual time=907.676..947.328 rows=191652 loops=1)
        Workers Planned: 1
        Workers Launched: 1
        Buffers: shared hit=4890
        ->  Partial HashAggregate  (cost=25007.46..25199.11 rows=19165 width=60) (actual time=904.985..928.217 rows=95826 loops=2)
              Group Key: c.counter_id, c.ts
              Batches: 1  Memory Usage: 21521kB
              Buffers: shared hit=4890
              Worker 0:  Batches: 1  Memory Usage: 21521kB
              ->  Parallel Hash Left Join  (cost=5260.41..20498.00 rows=450946 width=24) (actual time=42.209..749.471 rows=383304 loops=2)
                    Hash Cond: ((c.counter_id = r.counter_id) AND ((((c.ts AT TIME ZONE 'Europe/Paris'::text) - ((k.semaine)::double precision * '7 days'::interval)) AT TIME ZONE 'Europe/Paris'::text) = r.ts))
                    Buffers: shared hit=4890
                    ->  Nested Loop  (cost=0.00..12588.25 rows=450946 width=24) (actual time=0.327..99.907 rows=383304 loops=2)
                          Buffers: shared hit=2442
                          ->  Parallel Seq Scan on counts_hourly c  (cost=0.00..3569.36 rows=112736 width=20) (actual time=0.307..10.725 rows=95826 loops=2)
                                Buffers: shared hit=2442
                          ->  Function Scan on generate_series k  (cost=0.00..0.04 rows=4 width=4) (actual time=0.000..0.000 rows=4 loops=191652)
                    ->  Parallel Hash  (cost=3569.36..3569.36 rows=112736 width=20) (actual time=41.071..41.071 rows=95826 loops=2)
                          Buckets: 262144  Batches: 1  Memory Usage: 12576kB
                          Buffers: shared hit=2442
                          ->  Parallel Seq Scan on counts_hourly r  (cost=0.00..3569.36 rows=112736 width=20) (actual time=0.809..10.419 rows=95826 loops=2)
                                Buffers: shared hit=2442
Planning:
  Buffers: shared hit=118
Planning Time: 0.788 ms
Execution Time: 1171.230 ms
```

## Plan APRÈS (Docker, PostgreSQL 17)

```
Seq Scan on mv_indice_horaire  (cost=0.00..3516.52 rows=191652 width=35) (actual time=0.023..10.268 rows=191652 loops=1)
  Buffers: shared hit=1600
Planning:
  Buffers: shared hit=7
Planning Time: 0.058 ms
Execution Time: 16.190 ms
```

-- Fil rouge — Objets SQL utilisés par le pipeline (etl/run.py), rejouables à chaque run.
-- Ce sont les MÊMES définitions que Q3 (vue matérialisée) et Q4 (pannes) de fr_02_requetes_metier.sql,
-- sans les EXPLAIN ni les requêtes d'affichage. Toute modification doit être faite dans les deux fichiers.

-- Q4 : pannes probables (>= 24 h consécutives à 0 sur un compteur habituellement actif)
CREATE OR REPLACE VIEW v_pannes AS
WITH zeros AS (
    SELECT counter_id, ts,
           ts - ROW_NUMBER() OVER (PARTITION BY counter_id ORDER BY ts) * INTERVAL '1 hour' AS ilot
    FROM counts_hourly
    WHERE passages = 0
),
ilots AS (
    SELECT counter_id,
           min(ts)                      AS debut,
           max(ts) + INTERVAL '1 hour'  AS fin,          -- fin exclue
           count(*)                     AS nb_heures
    FROM zeros
    GROUP BY counter_id, ilot
),
activite AS (
    SELECT counter_id, avg(passages) AS moyenne_horaire
    FROM counts_hourly
    GROUP BY counter_id
)
SELECT i.counter_id, i.debut, i.fin, i.nb_heures
FROM ilots i
JOIN activite a USING (counter_id)
WHERE i.nb_heures >= 24
  AND a.moyenne_horaire >= 2;

-- Q3 : Q2 matérialisée (rafraîchie par le pipeline après chaque chargement)
CREATE MATERIALIZED VIEW IF NOT EXISTS mv_indice_horaire AS
SELECT c.counter_id, c.ts, c.passages AS observe,
       count(r.passages)::int AS nb_semaines_ref,
       round(avg(r.passages), 2) AS moyenne_ref,
       round(c.passages / NULLIF(avg(r.passages), 0), 2) AS indice
FROM counts_hourly c
CROSS JOIN generate_series(1, 4) AS k(semaine)
LEFT JOIN counts_hourly r
       ON r.counter_id = c.counter_id
      AND r.ts = ((c.ts AT TIME ZONE 'Europe/Paris') - k.semaine * INTERVAL '7 days') AT TIME ZONE 'Europe/Paris'
GROUP BY c.counter_id, c.ts, c.passages;
CREATE UNIQUE INDEX IF NOT EXISTS mv_indice_horaire_pk ON mv_indice_horaire (counter_id, ts);

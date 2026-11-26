-- Fil rouge — Requêtes métier (créneaux fil rouge des séances 2 et 3) — RENDU DE GROUPE
-- Tables : counters, counts_hourly (cf. fr_01_schema.sql)
-- Base : metropole

-- Les dates sont stockées en UTC. On travaille en heure de Paris pour que
-- « même jour de semaine, même heure » corresponde à l'heure locale
-- (et que ts - 7 jours reste à la même heure locale lors des changements d'heure).
SET TIME ZONE 'Europe/Paris';


-- ===== Séance 2 =====

-- Q1. Calendrier complet : pour UN compteur, toutes les heures entre sa première
--     et sa dernière mesure, avec le nombre de passages ou NULL si l'heure manque.

-- Q1a. Calendrier complet d'un compteur (ici CPT-001 : changer l'identifiant au besoin)
WITH bornes AS (
    SELECT min(ts) AS premiere, max(ts) AS derniere
    FROM counts_hourly
    WHERE counter_id = 'CPT-001'
),
calendrier AS (
    SELECT generate_series(premiere, derniere, INTERVAL '1 hour') AS ts
    FROM bornes
)
SELECT cal.ts,
       c.passages                 -- NULL si l'heure manque
FROM calendrier cal
LEFT JOIN counts_hourly c
       ON c.counter_id = 'CPT-001'
      AND c.ts = cal.ts
ORDER BY cal.ts;

-- Q1b. Combien d'heures manquent par compteur ?
--      Même logique, appliquée à tous les compteurs avec LATERAL.
WITH bornes AS (
    SELECT counter_id, min(ts) AS premiere, max(ts) AS derniere
    FROM counts_hourly
    GROUP BY counter_id
),
calendrier AS (
    SELECT b.counter_id, h.ts
    FROM bornes b
    CROSS JOIN LATERAL generate_series(b.premiere, b.derniere, INTERVAL '1 hour') AS h(ts)
)
SELECT cal.counter_id,
       co.name,
       count(*)                                        AS heures_attendues,
       count(c.ts)                                     AS heures_presentes,
       count(*) - count(c.ts)                          AS heures_manquantes,
       round(100.0 * (count(*) - count(c.ts)) / count(*), 2) AS pct_manquant
FROM calendrier cal
LEFT JOIN counts_hourly c
       ON c.counter_id = cal.counter_id
      AND c.ts = cal.ts
JOIN counters co ON co.counter_id = cal.counter_id
GROUP BY cal.counter_id, co.name
ORDER BY heures_manquantes DESC, cal.counter_id;


-- Q2. Pour chaque compteur et chaque heure, comparer les passages à la moyenne
--     des 4 mêmes créneaux (même jour de semaine, même heure) des 4 semaines
--     précédentes. Indice = observé / moyenne.
--
-- Choix : auto-jointure sur ts - k semaines (k = 1..4) plutôt que LAG(passages, 168),
-- car LAG suppose une série SANS trou (sinon le décalage de 168 lignes ne tombe
-- plus sur la même heure). Ici il manque 80 h par compteur.
-- La jointure est une ÉGALITÉ (r.ts = c.ts - k semaines) : PostgreSQL peut alors
-- utiliser la clé (counter_id, ts). Écrite avec « r.ts IN (c.ts - 7 j, …) », la même
-- requête ne joint que sur counter_id puis filtre : plusieurs milliards de
-- comparaisons (en test : pas terminée au bout de 2 minutes, contre environ 1 s ici).
-- Une semaine de référence absente est ignorée (moyenne sur les semaines présentes) ;
-- nb_semaines_ref permet de filtrer les références trop fragiles.
-- Indice NULL si aucune référence ou référence moyenne nulle (jamais de division par 0).
SELECT c.counter_id,
       c.ts,
       c.passages                                          AS observe,
       count(r.passages)                                   AS nb_semaines_ref,
       round(avg(r.passages), 2)                           AS moyenne_ref,
       round(c.passages / NULLIF(avg(r.passages), 0), 2)   AS indice
FROM counts_hourly c
CROSS JOIN generate_series(1, 4) AS k(semaine)          -- les 4 semaines précédentes
LEFT JOIN counts_hourly r
       ON r.counter_id = c.counter_id
      AND r.ts = ((c.ts AT TIME ZONE 'Europe/Paris') - k.semaine * INTERVAL '7 days')
                    AT TIME ZONE 'Europe/Paris'                    -- même jour, même heure locale
GROUP BY c.counter_id, c.ts, c.passages
ORDER BY c.counter_id, c.ts;


-- ===== Séance 3 =====
-- Q3. Mesurez Q2 avec EXPLAIN (ANALYZE, BUFFERS) sur toute la table.
--     Proposez et mesurez UNE optimisation (index, réécriture, partitionnement par mois, vue matérialisée).
--     Collez plan avant / plan après et le gain dans docs/optimisation.md.
--
-- Diagnostic (voir docs/optimisation.md) : Q2 lit 2 fois toute la table, fait 766 000 sondes de hachage
-- (191 652 heures x 4 semaines) puis un GROUP BY dont PostgreSQL sous-estime le nombre de groupes
-- (19 165 estimés pour 191 652 réels) : l'agrégat déborde sur disque. Et ce calcul est refait à chaque
-- lecture alors que les données ne changent qu'au chargement.
-- Optimisation retenue : VUE MATÉRIALISÉE de Q2, rafraîchie par le pipeline après chaque chargement,
-- avec un index unique (counter_id, ts) pour les lectures ciblées et REFRESH ... CONCURRENTLY.

-- Q3a. AVANT : Q2 calculée à la volée
EXPLAIN (ANALYZE, BUFFERS)
SELECT c.counter_id, c.ts, c.passages AS observe,
       count(r.passages) AS nb_semaines_ref,
       round(avg(r.passages), 2) AS moyenne_ref,
       round(c.passages / NULLIF(avg(r.passages), 0), 2) AS indice
FROM counts_hourly c
CROSS JOIN generate_series(1, 4) AS k(semaine)
LEFT JOIN counts_hourly r
       ON r.counter_id = c.counter_id
      AND r.ts = ((c.ts AT TIME ZONE 'Europe/Paris') - k.semaine * INTERVAL '7 days') AT TIME ZONE 'Europe/Paris'
GROUP BY c.counter_id, c.ts, c.passages;

-- Q3b. OPTIMISATION : vue matérialisée (calcul fait une fois, au chargement)
DROP MATERIALIZED VIEW IF EXISTS mv_indice_horaire;
CREATE MATERIALIZED VIEW mv_indice_horaire AS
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
CREATE UNIQUE INDEX mv_indice_horaire_pk ON mv_indice_horaire (counter_id, ts);
ANALYZE mv_indice_horaire;
-- Après chaque chargement (fait par le pipeline) :
--   REFRESH MATERIALIZED VIEW CONCURRENTLY mv_indice_horaire;

-- Q3c. APRÈS : même résultat lu dans la vue matérialisée
EXPLAIN (ANALYZE, BUFFERS)
SELECT * FROM mv_indice_horaire;

-- Q3d. Lecture typique (un compteur, un mois) : avant / après
EXPLAIN (ANALYZE, BUFFERS)
SELECT c.counter_id, c.ts, c.passages, avg(r.passages)
FROM counts_hourly c
CROSS JOIN generate_series(1, 4) AS k(semaine)
LEFT JOIN counts_hourly r ON r.counter_id = c.counter_id AND r.ts = ((c.ts AT TIME ZONE 'Europe/Paris') - k.semaine * INTERVAL '7 days') AT TIME ZONE 'Europe/Paris'
WHERE c.counter_id = 'CPT-007' AND c.ts >= '2026-06-01' AND c.ts < '2026-07-01'
GROUP BY c.counter_id, c.ts, c.passages;

EXPLAIN (ANALYZE, BUFFERS)
SELECT * FROM mv_indice_horaire
WHERE counter_id = 'CPT-007' AND ts >= '2026-06-01' AND ts < '2026-07-01';


-- ===== Bonus qualité (utile pour la séance 5) =====
-- Q4. Détectez les pannes probables : séquences d'au moins 24 heures consécutives à 0 passage
--     pour un compteur habituellement actif (technique « gaps and islands » avec ROW_NUMBER).
--
-- Principe : sur les seules heures à 0, ts - ROW_NUMBER() x 1 h est constant tant que les heures se
-- suivent (un « îlot ») et change dès qu'il y a un trou. On regroupe par îlot et on garde ceux de 24 h et plus.
-- « Habituellement actif » : moyenne horaire du compteur >= 2 passages (un compteur quasi vide la nuit
-- ET le jour n'est pas en panne, il est juste peu fréquenté).
-- Créée en VUE : l'indice (fr_03_indice.sql) exclut ces périodes des fenêtres et des références.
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

SELECT p.counter_id, co.name, p.debut, p.fin, p.nb_heures,
       round(p.nb_heures / 24.0, 1) AS nb_jours
FROM v_pannes p
JOIN counters co USING (counter_id)
ORDER BY p.counter_id, p.debut;

-- Synthèse par compteur
SELECT counter_id, count(*) AS nb_pannes, sum(nb_heures) AS heures_en_panne
FROM v_pannes
GROUP BY counter_id
ORDER BY heures_en_panne DESC;

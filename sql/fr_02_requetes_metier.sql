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
-- comparaisons, elle ne se termine pas en quelques minutes.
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
      AND r.ts = c.ts - k.semaine * INTERVAL '7 days'   -- même jour, même heure locale
GROUP BY c.counter_id, c.ts, c.passages
ORDER BY c.counter_id, c.ts;


-- ===== Séance 3 =====
-- Q3. Mesurez Q2 avec EXPLAIN (ANALYZE, BUFFERS) sur toute la table.
--     Proposez et mesurez UNE optimisation (index, réécriture, partitionnement par mois, vue matérialisée).
--     Collez plan avant / plan après et le gain dans docs/optimisation.md.

-- ===== Bonus qualité (utile pour la séance 5) =====
-- Q4. Détectez les pannes probables : séquences d'au moins 24 heures consécutives à 0 passage
--     pour un compteur habituellement actif (technique « gaps and islands » avec ROW_NUMBER).

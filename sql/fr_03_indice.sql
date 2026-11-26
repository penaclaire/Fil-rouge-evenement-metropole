-- Fil rouge — Livrable final : indice de surfréquentation par événement — RENDU DE GROUPE
--
-- Méthode imposée :
--  1. Zone : rattacher chaque lieu (venues) aux compteurs à moins de 800 m et aux stations Lovélo à moins de 500 m
--     -> remplir event_zone avec la fonction distance_m().
--  2. Fenêtre : de 1 h avant le début à 1 h après la fin de chaque occurrence (event_occurrences).
--  3. Référence : même créneau, même jour de semaine, sur les 4 semaines précédentes,
--     EN EXCLUANT les créneaux où un autre événement a lieu dans la même zone.
--  4. Indice = passages observés / passages de référence (moyenne). NULL si aucun capteur ou référence nulle.
--
-- Règles de qualité supplémentaires (fiche de la séance) :
--  - les périodes de panne détectées en Q4 (vue v_pannes, fr_02) sont exclues des fenêtres et des références ;
--  - une fenêtre incomplète (heure manquante) est exclue elle aussi : une somme sur 3 heures au lieu de 4
--    ferait baisser artificiellement l'observé ou la référence ;
--  - les occurrences d'événements ANNULÉS n'ont pas d'indice (rien ne s'est passé) et ne bloquent pas les
--    références des autres ;
--  - un indice n'est jamais 0 par défaut : sans capteur, sans observation valide ou sans référence -> NULL.
--
-- Prérequis : fr_01_schema.sql, données chargées, vue v_pannes (fr_02_requetes_metier.sql, Q4).
-- Ce fichier est rejouable (le pipeline l'exécute à chaque run).


-- =====================================================================
-- R1. Rattachement des lieux aux capteurs proches (event_zone)
-- =====================================================================
-- Idempotent : on recalcule entièrement la table (les lieux ou capteurs ont pu changer).
DELETE FROM event_zone;

INSERT INTO event_zone (venue_id, sensor_kind, sensor_id, distance_m)
SELECT v.venue_id, 'counter', c.counter_id,
       round(distance_m(v.lat, v.lon, c.lat, c.lon)::numeric, 1)
FROM venues v
JOIN counters c ON c.lat IS NOT NULL AND c.lon IS NOT NULL
WHERE v.lat IS NOT NULL AND v.lon IS NOT NULL
  AND distance_m(v.lat, v.lon, c.lat, c.lon) <= 800
UNION ALL
SELECT v.venue_id, 'lovelo', s.station_id,
       round(distance_m(v.lat, v.lon, s.lat, s.lon)::numeric, 1)
FROM venues v
JOIN lovelo_stations s ON s.lat IS NOT NULL AND s.lon IS NOT NULL
WHERE v.lat IS NOT NULL AND v.lon IS NOT NULL
  AND distance_m(v.lat, v.lon, s.lat, s.lon) <= 500;

-- Contrôle : capteurs rattachés par lieu
SELECT v.name, v.city,
       count(*) FILTER (WHERE z.sensor_kind = 'counter') AS nb_compteurs_800m,
       count(*) FILTER (WHERE z.sensor_kind = 'lovelo')  AS nb_stations_500m,
       min(z.distance_m) FILTER (WHERE z.sensor_kind = 'counter') AS compteur_le_plus_proche_m
FROM venues v
LEFT JOIN event_zone z USING (venue_id)
GROUP BY v.venue_id, v.name, v.city
ORDER BY nb_compteurs_800m DESC, v.name;


-- =====================================================================
-- R2. Indice par occurrence et par compteur
-- =====================================================================
-- v_indice_detail : une ligne par (occurrence, compteur de la zone), avec le diagnostic.
-- v_indice_evenement : la vue demandée, avec exactement les colonnes de l'énoncé.
DROP VIEW IF EXISTS v_indice_evenement;
DROP VIEW IF EXISTS v_indice_detail;

CREATE VIEW v_indice_detail AS
WITH occ AS (                       -- occurrences à évaluer (hors événements annulés)
    SELECT o.event_uid, o.begin_ts, o.end_ts, e.venue_id
    FROM event_occurrences o
    JOIN events e USING (event_uid)
    WHERE e.status IS DISTINCT FROM 'annule'
),
occ_capteur AS (                    -- occurrence x compteur à moins de 800 m (NULL si aucun)
    SELECT occ.*, z.sensor_id AS counter_id
    FROM occ
    LEFT JOIN event_zone z ON z.venue_id = occ.venue_id AND z.sensor_kind = 'counter'
),
fenetres AS (                       -- semaine 0 = observée ; 1 à 4 = références
    -- Décalage calculé en heure de Paris : « même heure » reste vraie aux changements d'heure.
    SELECT oc.event_uid, oc.begin_ts, oc.counter_id, k.semaine,
           (((oc.begin_ts - INTERVAL '1 hour') AT TIME ZONE 'Europe/Paris')
              - k.semaine * INTERVAL '7 days') AT TIME ZONE 'Europe/Paris' AS debut,
           (((oc.end_ts + INTERVAL '1 hour') AT TIME ZONE 'Europe/Paris')
              - k.semaine * INTERVAL '7 days') AT TIME ZONE 'Europe/Paris' AS fin
    FROM occ_capteur oc
    CROSS JOIN generate_series(0, 4) AS k(semaine)
    WHERE oc.counter_id IS NOT NULL
),
fen_heures AS (                     -- chaque fenêtre découpée en heures (granularité des comptages)
    SELECT f.event_uid, f.begin_ts, f.counter_id, f.semaine, h.ts
    FROM fenetres f
    CROSS JOIN LATERAL generate_series(date_trunc('hour', f.debut), f.fin - INTERVAL '1 second',
                                       INTERVAL '1 hour') AS h(ts)
),
heures_occupees AS (                -- heures où un événement (non annulé) a lieu dans la zone du compteur
    SELECT DISTINCT z.sensor_id AS counter_id, h.ts
    FROM event_occurrences o
    JOIN events e USING (event_uid)
    JOIN event_zone z ON z.venue_id = e.venue_id AND z.sensor_kind = 'counter'
    CROSS JOIN LATERAL generate_series(date_trunc('hour', o.begin_ts - INTERVAL '1 hour'),
                                       o.end_ts + INTERVAL '1 hour' - INTERVAL '1 second',
                                       INTERVAL '1 hour') AS h(ts)
    WHERE e.status IS DISTINCT FROM 'annule'
),
heures_en_panne AS (                -- heures des pannes détectées en Q4
    SELECT p.counter_id, h.ts
    FROM v_pannes p
    CROSS JOIN LATERAL generate_series(p.debut, p.fin - INTERVAL '1 second', INTERVAL '1 hour') AS h(ts)
),
mesures AS (                        -- une ligne par fenêtre : somme des passages + diagnostic
    SELECT fh.event_uid, fh.begin_ts, fh.counter_id, fh.semaine,
           sum(c.passages)                                AS passages,
           count(*) = count(c.passages)                   AS complete,
           bool_or(p.ts IS NOT NULL)                      AS en_panne,
           fh.semaine > 0 AND bool_or(o.ts IS NOT NULL)   AS autre_evenement
    FROM fen_heures fh
    LEFT JOIN counts_hourly   c ON c.counter_id = fh.counter_id AND c.ts = fh.ts
    LEFT JOIN heures_en_panne p ON p.counter_id = fh.counter_id AND p.ts = fh.ts
    LEFT JOIN heures_occupees o ON o.counter_id = fh.counter_id AND o.ts = fh.ts
    GROUP BY fh.event_uid, fh.begin_ts, fh.counter_id, fh.semaine
),
valides AS (
    SELECT *, (complete AND NOT en_panne AND NOT autre_evenement) AS valide
    FROM mesures
),
agregat AS (
    SELECT event_uid, begin_ts, counter_id,
           max(passages)  FILTER (WHERE semaine = 0 AND valide)  AS observe,
           avg(passages)  FILTER (WHERE semaine > 0 AND valide)  AS attendu,
           count(*)       FILTER (WHERE semaine > 0 AND valide)  AS nb_semaines_ref,
           bool_or(NOT valide) FILTER (WHERE semaine = 0)        AS observe_invalide
    FROM valides
    GROUP BY event_uid, begin_ts, counter_id
)
SELECT a.event_uid, a.begin_ts, a.counter_id,
       a.observe,
       round(a.attendu, 2)                         AS attendu,
       -- 0 passage sur toute une fenêtre d'un compteur actif = panne courte (< 24 h) probable : NULL, pas 0
       round(NULLIF(a.observe, 0) / NULLIF(a.attendu, 0), 3)  AS indice,
       a.nb_semaines_ref,
       CASE WHEN a.observe_invalide       THEN 'fenetre_en_panne_ou_incomplete'
            WHEN a.nb_semaines_ref = 0    THEN 'aucune_reference_valide'
            WHEN a.attendu = 0            THEN 'reference_nulle'
            WHEN a.observe = 0            THEN 'observe_nul_suspect'
            ELSE 'ok' END                          AS statut
FROM agregat a
UNION ALL                                           -- occurrences sans aucun compteur à 800 m
SELECT oc.event_uid, oc.begin_ts, NULL, NULL, NULL, NULL, 0, 'aucun_capteur'
FROM occ_capteur oc
WHERE oc.counter_id IS NULL;

CREATE VIEW v_indice_evenement AS
SELECT event_uid, begin_ts, counter_id, observe, attendu, indice
FROM v_indice_detail;

-- Contrôles : répartition des statuts, et jamais d'indice à 0 « par défaut »
SELECT statut, count(*) AS nb_lignes, count(indice) AS nb_indices
FROM v_indice_detail
GROUP BY statut
ORDER BY nb_lignes DESC;


-- =====================================================================
-- R3. Top 10 des événements par indice moyen (RANK)
-- =====================================================================
-- Indice moyen d'un événement = moyenne de ses indices valides (toutes occurrences, tous compteurs).
-- On exige au moins 3 mesures pour éviter qu'une seule heure exceptionnelle fasse le classement.
WITH par_evenement AS (
    SELECT i.event_uid,
           avg(i.indice)                   AS indice_moyen,
           count(i.indice)                 AS nb_mesures,
           count(DISTINCT i.begin_ts)      AS nb_occurrences
    FROM v_indice_evenement i
    WHERE i.indice IS NOT NULL
    GROUP BY i.event_uid
    HAVING count(i.indice) >= 3
),
classement AS (
    SELECT p.*, RANK() OVER (ORDER BY p.indice_moyen DESC) AS rang
    FROM par_evenement p
)
SELECT c.rang, c.event_uid, e.title, v.name AS lieu, v.city,
       round(c.indice_moyen, 2) AS indice_moyen, c.nb_mesures, c.nb_occurrences
FROM classement c
JOIN events e USING (event_uid)
JOIN venues v USING (venue_id)
WHERE c.rang <= 10
ORDER BY c.rang, c.event_uid;


-- =====================================================================
-- R4. Couverture : part des événements sans aucun capteur à proximité
-- =====================================================================
WITH avec_indice AS MATERIALIZED (       -- événements ayant au moins un indice (vue évaluée une fois)
    SELECT DISTINCT event_uid FROM v_indice_evenement WHERE indice IS NOT NULL
),
ev AS (
    SELECT e.event_uid,
           EXISTS (SELECT 1 FROM event_zone z
                   WHERE z.venue_id = e.venue_id AND z.sensor_kind = 'counter') AS a_compteur,
           EXISTS (SELECT 1 FROM event_zone z
                   WHERE z.venue_id = e.venue_id AND z.sensor_kind = 'lovelo')  AS a_station,
           e.event_uid IN (SELECT event_uid FROM avec_indice)                    AS a_indice
    FROM events e
    WHERE e.status IS DISTINCT FROM 'annule'
)
SELECT count(*)                                                        AS nb_evenements,
       count(*) FILTER (WHERE NOT a_compteur)                          AS sans_compteur_800m,
       round(100.0 * count(*) FILTER (WHERE NOT a_compteur) / count(*), 1) AS pct_sans_compteur,
       round(100.0 * count(*) FILTER (WHERE NOT a_station) / count(*), 1)  AS pct_sans_station_lovelo,
       round(100.0 * count(*) FILTER (WHERE NOT a_indice) / count(*), 1)   AS pct_sans_indice_calculable
FROM ev;


-- =====================================================================
-- R5. (option Lovélo) Baisse moyenne des vélos disponibles pendant la fenêtre vs la référence
-- =====================================================================
-- Nécessite un HISTORIQUE de relevés (lovelo_status) couvrant les dates des événements : le flux GBFS
-- est temps réel, il faut donc laisser tourner lovelo_collector.py AVANT les événements étudiés.
-- Sans historique, la requête renvoie des NULL (c'est le cas avec le jeu de secours).
WITH fen AS (
    SELECT o.event_uid, o.begin_ts, z.sensor_id AS station_id, k.semaine,
           (((o.begin_ts - INTERVAL '1 hour') AT TIME ZONE 'Europe/Paris') - k.semaine * INTERVAL '7 days')
               AT TIME ZONE 'Europe/Paris' AS debut,
           (((o.end_ts + INTERVAL '1 hour') AT TIME ZONE 'Europe/Paris') - k.semaine * INTERVAL '7 days')
               AT TIME ZONE 'Europe/Paris' AS fin
    FROM event_occurrences o
    JOIN events e USING (event_uid)
    JOIN event_zone z ON z.venue_id = e.venue_id AND z.sensor_kind = 'lovelo'
    CROSS JOIN generate_series(0, 4) AS k(semaine)
    WHERE e.status IS DISTINCT FROM 'annule'
),
moy AS (
    SELECT f.event_uid, f.begin_ts, f.station_id, f.semaine, avg(s.bikes_available) AS velos_moyens
    FROM fen f
    JOIN lovelo_status s ON s.station_id = f.station_id AND s.reported_at >= f.debut AND s.reported_at < f.fin
    GROUP BY f.event_uid, f.begin_ts, f.station_id, f.semaine
),
par_occurrence AS (
    SELECT event_uid, begin_ts, station_id,
           avg(velos_moyens) FILTER (WHERE semaine = 0) AS velos_pendant,
           avg(velos_moyens) FILTER (WHERE semaine > 0) AS velos_reference
    FROM moy
    GROUP BY event_uid, begin_ts, station_id
)
SELECT count(*) FILTER (WHERE velos_pendant IS NOT NULL AND velos_reference IS NOT NULL) AS nb_mesures,
       round(avg(velos_reference - velos_pendant), 2)                        AS baisse_moyenne_velos,
       round(100 * avg((velos_reference - velos_pendant) / NULLIF(velos_reference, 0)), 1) AS baisse_moyenne_pct
FROM par_occurrence;

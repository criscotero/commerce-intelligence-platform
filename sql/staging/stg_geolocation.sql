/*
@model       stg_geolocation
@layer       staging
@grain       one row per zip_code_prefix
@description THE dataset's principal fan-out hazard. The source geolocation
             table holds one row per captured coordinate, so a single zip
             prefix can appear thousands of times. Joining it raw to customers
             or sellers multiplies every downstream monetary measure. This model
             collapses it to exactly one row per prefix: mean coordinate, modal
             city/state, and the sample size behind both. Downstream code is
             only ever allowed to join to *this* model.
@depends_on  raw.raw_geolocation
@test        unique: zip_code_prefix
@test        not_null: zip_code_prefix, state, latitude, longitude
@test        expression: sample_points >= 1
*/
WITH cleaned AS (
    SELECT
        LPAD(TRIM(geolocation_zip_code_prefix), 5, '0')   AS zip_code_prefix,
        CAST(NULLIF(TRIM(geolocation_lat), '') AS NUMERIC(10, 6)) AS latitude,
        CAST(NULLIF(TRIM(geolocation_lng), '') AS NUMERIC(10, 6)) AS longitude,
        LOWER(TRIM(geolocation_city))                     AS city,
        UPPER(TRIM(geolocation_state))                    AS state
    FROM raw.raw_geolocation
    WHERE NULLIF(TRIM(geolocation_lat), '') IS NOT NULL
      AND NULLIF(TRIM(geolocation_lng), '') IS NOT NULL
),

-- Coordinates outside Brazil's bounding box are capture errors, not places.
in_bounds AS (
    SELECT *
    FROM cleaned
    WHERE latitude BETWEEN -35.0 AND 6.0
      AND longitude BETWEEN -75.0 AND -32.0
),

centroid AS (
    SELECT
        zip_code_prefix,
        ROUND(AVG(latitude), 6)  AS latitude,
        ROUND(AVG(longitude), 6) AS longitude,
        COUNT(*)                 AS sample_points
    FROM in_bounds
    GROUP BY zip_code_prefix
),

-- A prefix can straddle municipality boundaries; take the most frequently
-- observed city/state pair, breaking ties alphabetically so the build is
-- deterministic rather than dependent on scan order.
place_ranked AS (
    SELECT
        zip_code_prefix,
        city,
        state,
        COUNT(*)                                                         AS observations,
        ROW_NUMBER() OVER (
            PARTITION BY zip_code_prefix
            ORDER BY COUNT(*) DESC, city ASC, state ASC
        )                                                                AS place_rank
    FROM in_bounds
    GROUP BY zip_code_prefix, city, state
)

SELECT
    centroid.zip_code_prefix,
    place_ranked.city,
    place_ranked.state,
    centroid.latitude,
    centroid.longitude,
    centroid.sample_points,
    place_ranked.observations AS modal_place_observations
FROM centroid
INNER JOIN place_ranked
    ON centroid.zip_code_prefix = place_ranked.zip_code_prefix
   AND place_ranked.place_rank = 1

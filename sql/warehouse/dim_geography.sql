/*
@model       dim_geography
@layer       warehouse
@grain       one row per zip_code_prefix
@description Conformed geography for both customers and sellers, keyed on the
             5-digit Brazilian zip prefix. Built from the prefixes that actually
             occur in stg_customers and stg_sellers, then enriched from the
             already-collapsed stg_geolocation. The enrichment is a LEFT JOIN on
             purpose: a few hundred prefixes have no coordinate sample, and
             dropping them would silently remove real orders from geographic
             analysis. Region follows the IBGE five-region grouping.
@depends_on  staging.stg_customers
@depends_on  staging.stg_sellers
@depends_on  staging.stg_geolocation
@test        unique: zip_code_prefix
@test        not_null: zip_code_prefix, state, region
@test        accepted_values: region in (Norte|Nordeste|Centro-Oeste|Sudeste|Sul|Desconhecida)
*/
WITH observed_prefixes AS (
    SELECT
        customer_zip_code_prefix AS zip_code_prefix,
        customer_city            AS city,
        customer_state           AS state
    FROM staging.stg_customers

    UNION ALL

    SELECT
        seller_zip_code_prefix,
        seller_city,
        seller_state
    FROM staging.stg_sellers
),

-- One prefix can be written with slightly different city spellings. Take the
-- most frequent spelling, ties broken alphabetically for determinism.
ranked AS (
    SELECT
        zip_code_prefix,
        city,
        state,
        COUNT(*) AS observations,
        ROW_NUMBER() OVER (
            PARTITION BY zip_code_prefix
            ORDER BY COUNT(*) DESC, city ASC, state ASC
        ) AS place_rank
    FROM observed_prefixes
    GROUP BY zip_code_prefix, city, state
),

canonical AS (
    SELECT zip_code_prefix, city, state
    FROM ranked
    WHERE place_rank = 1
)

SELECT
    canonical.zip_code_prefix,
    COALESCE(geo.city, canonical.city)   AS city,
    canonical.state                      AS state,
    CASE canonical.state
        WHEN 'AC' THEN 'Norte'        WHEN 'AP' THEN 'Norte'
        WHEN 'AM' THEN 'Norte'        WHEN 'PA' THEN 'Norte'
        WHEN 'RO' THEN 'Norte'        WHEN 'RR' THEN 'Norte'
        WHEN 'TO' THEN 'Norte'
        WHEN 'AL' THEN 'Nordeste'     WHEN 'BA' THEN 'Nordeste'
        WHEN 'CE' THEN 'Nordeste'     WHEN 'MA' THEN 'Nordeste'
        WHEN 'PB' THEN 'Nordeste'     WHEN 'PE' THEN 'Nordeste'
        WHEN 'PI' THEN 'Nordeste'     WHEN 'RN' THEN 'Nordeste'
        WHEN 'SE' THEN 'Nordeste'
        WHEN 'DF' THEN 'Centro-Oeste' WHEN 'GO' THEN 'Centro-Oeste'
        WHEN 'MT' THEN 'Centro-Oeste' WHEN 'MS' THEN 'Centro-Oeste'
        WHEN 'ES' THEN 'Sudeste'      WHEN 'MG' THEN 'Sudeste'
        WHEN 'RJ' THEN 'Sudeste'      WHEN 'SP' THEN 'Sudeste'
        WHEN 'PR' THEN 'Sul'          WHEN 'RS' THEN 'Sul'
        WHEN 'SC' THEN 'Sul'
        ELSE 'Desconhecida'
    END                                  AS region,
    geo.latitude,
    geo.longitude,
    CASE WHEN geo.zip_code_prefix IS NOT NULL THEN TRUE ELSE FALSE END AS has_coordinates,
    COALESCE(geo.sample_points, 0)       AS coordinate_sample_points
FROM canonical
LEFT JOIN staging.stg_geolocation AS geo
    ON canonical.zip_code_prefix = geo.zip_code_prefix

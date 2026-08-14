/*
@model       stg_products
@layer       staging
@grain       one row per product_id
@description Product catalogue. The source column names `product_name_lenght`
             and `product_description_lenght` are misspelled at source; they are
             corrected here once, at the boundary, rather than propagated.
             Missing category names are mapped to the reserved slug
             'sem_categoria' so that no item line is silently dropped by an
             inner join to the category dimension.
@depends_on  raw.raw_products
@test        unique: product_id
@test        not_null: product_id, product_category_name
@test        expression: product_weight_g IS NULL OR product_weight_g >= 0
*/
SELECT
    TRIM(product_id)                                                       AS product_id,
    COALESCE(NULLIF(LOWER(TRIM(product_category_name)), ''), 'sem_categoria')
                                                                           AS product_category_name,
    CAST(NULLIF(TRIM(product_name_lenght), '') AS INTEGER)                 AS product_name_length,
    CAST(NULLIF(TRIM(product_description_lenght), '') AS INTEGER)          AS product_description_length,
    CAST(NULLIF(TRIM(product_photos_qty), '') AS INTEGER)                  AS product_photos_qty,
    CAST(NULLIF(TRIM(product_weight_g), '') AS NUMERIC(12, 2))             AS product_weight_g,
    CAST(NULLIF(TRIM(product_length_cm), '') AS NUMERIC(12, 2))            AS product_length_cm,
    CAST(NULLIF(TRIM(product_height_cm), '') AS NUMERIC(12, 2))            AS product_height_cm,
    CAST(NULLIF(TRIM(product_width_cm), '') AS NUMERIC(12, 2))             AS product_width_cm
FROM raw.raw_products

/*
@model       stg_product_category_translation
@layer       staging
@grain       one row per product_category_name (Portuguese slug)
@description Portuguese to English category slug lookup shipped with the
             dataset. It is deliberately incomplete: a handful of live category
             slugs have no translation row. dim_category preserves those rather
             than dropping the products behind them.
@depends_on  raw.raw_product_category_translation
@test        unique: product_category_name
@test        not_null: product_category_name, product_category_name_english
*/
SELECT
    LOWER(TRIM(product_category_name))         AS product_category_name,
    LOWER(TRIM(product_category_name_english)) AS product_category_name_english
FROM raw.raw_product_category_translation
WHERE NULLIF(TRIM(product_category_name), '') IS NOT NULL

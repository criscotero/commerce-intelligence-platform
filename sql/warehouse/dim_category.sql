/*
@model       dim_category
@layer       warehouse
@grain       one row per product_category_name (Portuguese slug)
@description Product category dimension. Sourced from the categories that
             actually occur in the catalogue, LEFT JOINed to the shipped
             translation table. Untranslated slugs keep their Portuguese name in
             the English column and are flagged with `is_translated = FALSE`
             instead of being dropped - an inner join here would remove real
             products and quietly understate GMV for those categories.
@depends_on  staging.stg_products
@depends_on  staging.stg_product_category_translation
@test        unique: product_category_name
@test        not_null: product_category_name, product_category_name_english, is_translated
*/
WITH catalogue_categories AS (
    SELECT DISTINCT product_category_name
    FROM staging.stg_products
)

SELECT
    catalogue_categories.product_category_name,
    COALESCE(
        translation.product_category_name_english,
        CASE
            WHEN catalogue_categories.product_category_name = 'sem_categoria' THEN 'uncategorised'
            ELSE catalogue_categories.product_category_name
        END
    )                                                                     AS product_category_name_english,
    CASE WHEN translation.product_category_name IS NOT NULL
         THEN TRUE ELSE FALSE END                                         AS is_translated,
    CASE WHEN catalogue_categories.product_category_name = 'sem_categoria'
         THEN TRUE ELSE FALSE END                                         AS is_missing_at_source
FROM catalogue_categories
LEFT JOIN staging.stg_product_category_translation AS translation
    ON catalogue_categories.product_category_name = translation.product_category_name

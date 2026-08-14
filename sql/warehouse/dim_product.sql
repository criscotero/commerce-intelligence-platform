/*
@model       dim_product
@layer       warehouse
@grain       one row per product_id
@description Product dimension with the category attributes denormalised in
             from dim_category. Physical dimensions are combined into a shipping
             volume, which is the practical driver of freight cost and is used
             by the freight analyses.
@depends_on  staging.stg_products
@depends_on  warehouse.dim_category
@test        unique: product_id
@test        not_null: product_id, product_category_name, product_category_name_english
@test        relationship: product_category_name -> warehouse.dim_category.product_category_name
*/
SELECT
    products.product_id,
    products.product_category_name,
    category.product_category_name_english,
    category.is_translated                                        AS category_is_translated,
    products.product_name_length,
    products.product_description_length,
    products.product_photos_qty,
    products.product_weight_g,
    products.product_length_cm,
    products.product_height_cm,
    products.product_width_cm,
    CASE
        WHEN products.product_length_cm IS NULL
          OR products.product_height_cm IS NULL
          OR products.product_width_cm IS NULL
        THEN NULL
        ELSE ROUND(
            products.product_length_cm * products.product_height_cm * products.product_width_cm,
            2
        )
    END                                                           AS product_volume_cm3
FROM staging.stg_products AS products
INNER JOIN warehouse.dim_category AS category
    ON products.product_category_name = category.product_category_name

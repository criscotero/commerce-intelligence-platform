/*
@model       stg_sellers
@layer       staging
@grain       one row per seller_id
@description Typed marketplace seller records.
@depends_on  raw.raw_sellers
@test        unique: seller_id
@test        not_null: seller_id, seller_state
@test        expression: LENGTH(seller_state) = 2
*/
SELECT
    TRIM(seller_id)                                       AS seller_id,
    LPAD(TRIM(seller_zip_code_prefix), 5, '0')            AS seller_zip_code_prefix,
    LOWER(TRIM(seller_city))                              AS seller_city,
    UPPER(TRIM(seller_state))                             AS seller_state
FROM raw.raw_sellers

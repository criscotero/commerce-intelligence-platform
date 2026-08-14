/*
@model       dim_seller
@layer       warehouse
@grain       one row per seller_id
@description Seller dimension with conformed geography. Attributes only: all
             seller performance measures live in marts.mart_seller_scorecard so
             that the dimension stays stable and does not have to be rebuilt
             whenever a metric definition changes.
@depends_on  staging.stg_sellers
@depends_on  warehouse.dim_geography
@test        unique: seller_id
@test        not_null: seller_id, seller_state
@test        relationship: seller_zip_code_prefix -> warehouse.dim_geography.zip_code_prefix
*/
SELECT
    sellers.seller_id,
    sellers.seller_zip_code_prefix,
    COALESCE(geography.city, sellers.seller_city) AS seller_city,
    sellers.seller_state,
    geography.region                              AS seller_region,
    geography.latitude                            AS seller_latitude,
    geography.longitude                           AS seller_longitude
FROM staging.stg_sellers AS sellers
LEFT JOIN warehouse.dim_geography AS geography
    ON sellers.seller_zip_code_prefix = geography.zip_code_prefix

/*
@model       dim_customer
@layer       warehouse
@grain       one row per customer_id
@description Customer dimension at the *order-scoped* key, because that is the
             key orders join on. `customer_unique_id` is carried as an attribute
             and is the correct key for anything person-level (repeat purchase,
             lifetime value). The distinction is not cosmetic: counting
             `customer_id` treats every repeat buyer as a new person.
             Geography is joined 1:1 from dim_geography, which is already
             collapsed to one row per prefix.
@depends_on  staging.stg_customers
@depends_on  warehouse.dim_geography
@test        unique: customer_id
@test        not_null: customer_id, customer_unique_id, customer_state
@test        relationship: customer_zip_code_prefix -> warehouse.dim_geography.zip_code_prefix
*/
SELECT
    customers.customer_id,
    customers.customer_unique_id,
    customers.customer_zip_code_prefix,
    COALESCE(geography.city, customers.customer_city) AS customer_city,
    customers.customer_state,
    geography.region                                  AS customer_region,
    geography.latitude                                AS customer_latitude,
    geography.longitude                               AS customer_longitude
FROM staging.stg_customers AS customers
LEFT JOIN warehouse.dim_geography AS geography
    ON customers.customer_zip_code_prefix = geography.zip_code_prefix

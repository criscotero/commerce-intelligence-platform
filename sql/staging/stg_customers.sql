/*
@model       stg_customers
@layer       staging
@grain       one row per customer_id
@description Typed customer records. IMPORTANT: `customer_id` is issued per
             order, so this table is one row per *order-scoped customer record*,
             not one row per person. The stable person key is
             `customer_unique_id`, which repeats across this table. Counting
             customers with COUNT(customer_id) overstates the customer base by
             roughly 3% on the full Olist export.
@depends_on  raw.raw_customers
@test        unique: customer_id
@test        not_null: customer_id, customer_unique_id, customer_state
@test        expression: LENGTH(customer_state) = 2
*/
SELECT
    TRIM(customer_id)                                     AS customer_id,
    TRIM(customer_unique_id)                              AS customer_unique_id,
    LPAD(TRIM(customer_zip_code_prefix), 5, '0')          AS customer_zip_code_prefix,
    LOWER(TRIM(customer_city))                            AS customer_city,
    UPPER(TRIM(customer_state))                           AS customer_state
FROM raw.raw_customers

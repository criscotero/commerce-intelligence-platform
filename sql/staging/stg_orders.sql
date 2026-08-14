/*
@model       stg_orders
@layer       staging
@grain       one row per order_id
@description Typed order header. Timestamps are cast from the landed text; the
             promised delivery date is a *date*, so all delay arithmetic
             downstream compares dates, not timestamps, to avoid manufacturing
             sub-day lateness that the customer promise never expressed.
@depends_on  raw.raw_orders
@test        unique: order_id
@test        not_null: order_id, customer_id, order_status, order_purchase_timestamp
@test        accepted_values: order_status in (created|approved|invoiced|processing|shipped|delivered|unavailable|canceled)
@test        expression: order_delivered_customer_date IS NULL OR order_delivered_customer_date >= order_purchase_timestamp
*/
SELECT
    TRIM(order_id)                                                    AS order_id,
    TRIM(customer_id)                                                 AS customer_id,
    LOWER(TRIM(order_status))                                         AS order_status,
    CAST(NULLIF(TRIM(order_purchase_timestamp), '') AS TIMESTAMP)     AS order_purchase_timestamp,
    CAST(NULLIF(TRIM(order_approved_at), '') AS TIMESTAMP)            AS order_approved_at,
    CAST(NULLIF(TRIM(order_delivered_carrier_date), '') AS TIMESTAMP) AS order_delivered_carrier_date,
    CAST(NULLIF(TRIM(order_delivered_customer_date), '') AS TIMESTAMP) AS order_delivered_customer_date,
    CAST(CAST(NULLIF(TRIM(order_estimated_delivery_date), '') AS TIMESTAMP) AS DATE)
                                                                      AS order_estimated_delivery_date
FROM raw.raw_orders

/*
@model       fact_orders
@layer       warehouse
@grain       one row per order_id
@description Order-header fact carrying the delivery lifecycle. It deliberately
             holds NO monetary measures: money lives at item grain
             (fact_order_items) and at payment grain (fact_payments). Keeping
             them apart makes it structurally impossible to sum GMV from this
             table, which is the most common way order-level and item-level
             figures get mixed.

             Delay convention: positive = late, negative = early, 0 = met the
             promise. Delay is NULL - never 0 - for orders without a recorded
             delivery, so that missing deliveries cannot masquerade as punctual
             ones in an average.
@depends_on  staging.stg_orders
@depends_on  warehouse.dim_customer
@test        unique: order_id
@test        not_null: order_id, customer_id, order_status, order_purchase_date
@test        relationship: customer_id -> warehouse.dim_customer.customer_id
@test        accepted_values: order_status in (created|approved|invoiced|processing|shipped|delivered|unavailable|canceled)
@test        expression: NOT is_delivered OR delivery_delay_days IS NOT NULL
@test        expression: NOT is_late OR delivery_delay_days > 0
@test        expression: actual_delivery_days IS NULL OR actual_delivery_days >= 0
*/
WITH orders AS (
    SELECT
        stg_orders.order_id,
        stg_orders.customer_id,
        stg_orders.order_status,
        stg_orders.order_purchase_timestamp,
        stg_orders.order_approved_at,
        stg_orders.order_delivered_carrier_date,
        stg_orders.order_delivered_customer_date,
        stg_orders.order_estimated_delivery_date,
        CAST(stg_orders.order_purchase_timestamp AS DATE)        AS order_purchase_date,
        CAST(stg_orders.order_delivered_customer_date AS DATE)   AS order_delivered_date,
        CAST(stg_orders.order_delivered_carrier_date AS DATE)    AS carrier_handover_date
    FROM staging.stg_orders AS stg_orders
),

measured AS (
    SELECT
        orders.*,
        orders.order_estimated_delivery_date - orders.order_purchase_date AS estimated_delivery_days,
        orders.order_delivered_date          - orders.order_purchase_date AS actual_delivery_days,
        orders.order_delivered_date - orders.order_estimated_delivery_date AS delivery_delay_days,
        orders.carrier_handover_date - orders.order_purchase_date          AS seller_handover_days,
        orders.order_delivered_date - orders.carrier_handover_date         AS carrier_transit_days,
        CASE
            WHEN orders.order_status = 'delivered' AND orders.order_delivered_date IS NOT NULL
            THEN TRUE ELSE FALSE
        END AS is_delivered,
        CASE
            WHEN orders.order_status IN ('canceled', 'unavailable') THEN FALSE ELSE TRUE
        END AS is_valid_order
    FROM orders
)

SELECT
    measured.order_id,
    measured.customer_id,
    customer.customer_unique_id,
    customer.customer_state,
    customer.customer_city,
    customer.customer_region,
    customer.customer_zip_code_prefix,

    measured.order_status,
    measured.is_valid_order,
    measured.is_delivered,

    measured.order_purchase_timestamp,
    measured.order_purchase_date,
    measured.order_approved_at,
    measured.order_delivered_carrier_date,
    measured.order_delivered_customer_date,
    measured.order_estimated_delivery_date,
    measured.order_delivered_date,

    measured.estimated_delivery_days,
    measured.actual_delivery_days,
    measured.delivery_delay_days,
    measured.seller_handover_days,
    measured.carrier_transit_days,

    CASE
        WHEN NOT measured.is_delivered THEN FALSE
        WHEN measured.delivery_delay_days > 0 THEN TRUE
        ELSE FALSE
    END AS is_late,
    CASE
        WHEN NOT measured.is_delivered THEN FALSE
        WHEN measured.delivery_delay_days <= 0 THEN TRUE
        ELSE FALSE
    END AS is_on_time,

    CASE
        WHEN measured.delivery_delay_days IS NULL     THEN 'not_delivered'
        WHEN measured.delivery_delay_days <= -8       THEN 'early_8_plus'
        WHEN measured.delivery_delay_days <= -1       THEN 'early_1_7'
        WHEN measured.delivery_delay_days =   0       THEN 'on_promise_day'
        WHEN measured.delivery_delay_days <=  3       THEN 'late_1_3'
        WHEN measured.delivery_delay_days <=  7       THEN 'late_4_7'
        WHEN measured.delivery_delay_days <= 15       THEN 'late_8_15'
        ELSE 'late_16_plus'
    END AS delivery_delay_bucket,

    -- Data quality flag rather than a filter: 'delivered' with no delivery
    -- timestamp exists at source and is excluded from duration metrics by the
    -- is_delivered predicate, but analysts should be able to see the volume.
    CASE
        WHEN measured.order_status = 'delivered' AND measured.order_delivered_date IS NULL
        THEN TRUE ELSE FALSE
    END AS has_missing_delivery_timestamp
FROM measured
INNER JOIN warehouse.dim_customer AS customer
    ON measured.customer_id = customer.customer_id

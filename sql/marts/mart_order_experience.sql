/*
@model       mart_order_experience
@layer       marts
@grain       one row per order_id
@description The platform's central model: one row per order carrying its
             commercial value, its delivery outcome and its customer verdict.

             HOW FAN-OUT IS PREVENTED. Items, payments and reviews are each
             one-to-many against an order. Joining any two of them directly
             produces a cartesian product within the order and multiplies every
             monetary measure. This model therefore collapses each of the three
             to exactly one row per order in an isolated CTE *before* any join,
             and then LEFT JOINs three one-to-one relations onto the order
             spine. The row count of this model must equal the row count of
             fact_orders - the `row_count` and `unique` assertions below are the
             standing guard on that property, and tests/unit/test_fan_out.py
             encodes the failure mode itself.
@depends_on  warehouse.fact_orders
@depends_on  warehouse.fact_order_items
@depends_on  warehouse.fact_payments
@depends_on  warehouse.fact_reviews
@test        unique: order_id
@test        not_null: order_id, order_status, item_count
@test        relationship: order_id -> warehouse.fact_orders.order_id
@test        expression: gross_merchandise_value >= 0
@test        expression: item_count >= 0
@test        expression: review_count = 0 OR min_review_score BETWEEN 1 AND 5
*/
WITH item_rollup AS (
    SELECT
        order_id,
        COUNT(*)                                       AS item_count,
        COUNT(DISTINCT seller_id)                      AS seller_count,
        COUNT(DISTINCT product_id)                     AS product_count,
        COUNT(DISTINCT product_category_name_english)  AS category_count,
        SUM(item_price)                                AS gross_merchandise_value,
        SUM(freight_value)                             AS freight_amount,
        SUM(item_price) + SUM(freight_value)           AS merchandise_plus_freight,
        MAX(CASE WHEN is_shipping_limit_breach THEN 1 ELSE 0 END) AS shipping_limit_breach_flag,
        MIN(CASE WHEN is_intrastate_shipment  THEN 1 ELSE 0 END)  AS all_intrastate_flag
    FROM warehouse.fact_order_items
    GROUP BY order_id
),

payment_rollup AS (
    SELECT
        order_id,
        COUNT(*)                   AS payment_count,
        SUM(payment_value)         AS payment_amount,
        MAX(payment_installments)  AS max_installments
    FROM warehouse.fact_payments
    GROUP BY order_id
),

-- Deterministic "which instrument settled most of this order" attribution.
payment_primary AS (
    SELECT order_id, payment_type AS primary_payment_type
    FROM (
        SELECT
            order_id,
            payment_type,
            ROW_NUMBER() OVER (
                PARTITION BY order_id
                ORDER BY SUM(payment_value) DESC, payment_type ASC
            ) AS type_rank
        FROM warehouse.fact_payments
        GROUP BY order_id, payment_type
    ) AS ranked
    WHERE type_rank = 1
),

review_rollup AS (
    SELECT
        order_id,
        COUNT(*)                                                  AS review_count,
        MIN(review_score)                                         AS min_review_score,
        ROUND(AVG(CAST(review_score AS NUMERIC(10, 4))), 4)       AS avg_review_score,
        MAX(CASE WHEN is_negative_review THEN 1 ELSE 0 END)       AS negative_review_flag,
        MAX(CASE WHEN has_comment THEN 1 ELSE 0 END)              AS has_comment_flag
    FROM warehouse.fact_reviews
    GROUP BY order_id
)

SELECT
    orders.order_id,
    orders.customer_id,
    orders.customer_unique_id,
    orders.customer_state,
    orders.customer_region,
    orders.order_status,
    orders.is_valid_order,
    orders.is_delivered,
    orders.is_late,
    orders.is_on_time,
    orders.order_purchase_date,
    orders.order_estimated_delivery_date,
    orders.order_delivered_date,
    orders.estimated_delivery_days,
    orders.actual_delivery_days,
    orders.delivery_delay_days,
    orders.delivery_delay_bucket,
    orders.seller_handover_days,
    orders.carrier_transit_days,

    -- Commercial. COALESCE to 0 is correct here: an order with no item rows has
    -- zero merchandise value. It is NOT correct for the review and delay
    -- columns below, where absence means "unknown", not "zero".
    COALESCE(items.item_count, 0)                AS item_count,
    COALESCE(items.seller_count, 0)              AS seller_count,
    COALESCE(items.product_count, 0)             AS product_count,
    COALESCE(items.category_count, 0)            AS category_count,
    COALESCE(items.gross_merchandise_value, 0)   AS gross_merchandise_value,
    COALESCE(items.freight_amount, 0)            AS freight_amount,
    COALESCE(items.merchandise_plus_freight, 0)  AS merchandise_plus_freight,
    ROUND(
        COALESCE(items.freight_amount, 0) / NULLIF(items.gross_merchandise_value, 0), 4
    )                                            AS freight_to_order_ratio,
    CASE WHEN items.shipping_limit_breach_flag = 1 THEN TRUE ELSE FALSE END
                                                 AS has_shipping_limit_breach,
    CASE WHEN items.all_intrastate_flag = 1 THEN TRUE ELSE FALSE END
                                                 AS is_fully_intrastate,
    CASE WHEN COALESCE(items.seller_count, 0) = 1 THEN TRUE ELSE FALSE END
                                                 AS is_single_seller_order,

    -- Payments. Kept separate from GMV on purpose (ADR-0004).
    COALESCE(payments.payment_count, 0)          AS payment_count,
    payments.payment_amount,
    payments.max_installments,
    payment_primary.primary_payment_type,

    -- Experience.
    COALESCE(reviews.review_count, 0)            AS review_count,
    reviews.min_review_score,
    reviews.avg_review_score,
    CASE WHEN reviews.negative_review_flag = 1 THEN TRUE ELSE FALSE END AS has_negative_review,
    CASE WHEN reviews.has_comment_flag = 1 THEN TRUE ELSE FALSE END     AS has_review_comment,

    -- Exposure flag used by the `gmv_at_risk` metric. Association only: it
    -- marks orders where a bad outcome co-occurs with trade, and asserts
    -- nothing about revenue that would otherwise have been retained.
    CASE
        WHEN orders.is_late OR reviews.negative_review_flag = 1 THEN TRUE
        ELSE FALSE
    END AS is_experience_at_risk
FROM warehouse.fact_orders AS orders
LEFT JOIN item_rollup     AS items           ON orders.order_id = items.order_id
LEFT JOIN payment_rollup  AS payments        ON orders.order_id = payments.order_id
LEFT JOIN payment_primary AS payment_primary ON orders.order_id = payment_primary.order_id
LEFT JOIN review_rollup   AS reviews         ON orders.order_id = reviews.order_id

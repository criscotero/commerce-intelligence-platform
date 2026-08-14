/*
@model       mart_geography_delivery
@layer       marts
@grain       one row per customer_state
@description Delivery performance by Brazilian destination state. Order-grain
             throughout, so every rate here has an unambiguous denominator.

             `promise_padding_days` is the gap between the promise made at
             checkout and the delivery actually achieved. A state can have a
             high on-time rate *because* the promise is padded, not because
             fulfilment is fast; reading on-time rate without it is misleading,
             which is why both are published together.
@depends_on  marts.mart_order_experience
@test        unique: customer_state
@test        not_null: customer_state, order_count
@test        expression: order_count >= 1
@test        expression: on_time_delivery_rate IS NULL OR on_time_delivery_rate BETWEEN 0 AND 1
@test        expression: delivered_order_count <= order_count
*/
SELECT
    customer_state,
    MIN(customer_region)                                             AS customer_region,

    COUNT(*)                                                         AS order_count,
    COUNT(DISTINCT customer_unique_id)                               AS customer_count,
    SUM(gross_merchandise_value)                                     AS gross_merchandise_value,
    SUM(freight_amount)                                              AS freight_amount,
    ROUND(SUM(freight_amount) / NULLIF(SUM(gross_merchandise_value), 0), 4)
                                                                     AS freight_to_gmv_ratio,
    ROUND(SUM(gross_merchandise_value) / NULLIF(COUNT(*), 0), 2)     AS average_order_value,

    COUNT(*) FILTER (WHERE is_delivered)                             AS delivered_order_count,
    COUNT(*) FILTER (WHERE is_late)                                  AS late_order_count,
    ROUND(
        CAST(COUNT(*) FILTER (WHERE is_on_time) AS NUMERIC(18, 4))
        / NULLIF(COUNT(*) FILTER (WHERE is_delivered), 0), 4
    )                                                                AS on_time_delivery_rate,
    ROUND(AVG(CAST(actual_delivery_days AS NUMERIC(18, 4))), 2)      AS avg_actual_delivery_days,
    ROUND(AVG(CAST(estimated_delivery_days AS NUMERIC(18, 4))), 2)   AS avg_estimated_delivery_days,
    ROUND(AVG(CAST(delivery_delay_days AS NUMERIC(18, 4))), 2)       AS avg_delivery_delay_days,
    ROUND(
        AVG(CAST(estimated_delivery_days AS NUMERIC(18, 4)))
        - AVG(CAST(actual_delivery_days AS NUMERIC(18, 4))), 2
    )                                                                AS promise_padding_days,
    ROUND(AVG(CAST(seller_handover_days AS NUMERIC(18, 4))), 2)      AS avg_seller_handover_days,
    ROUND(AVG(CAST(carrier_transit_days AS NUMERIC(18, 4))), 2)      AS avg_carrier_transit_days,

    COUNT(*) FILTER (WHERE review_count > 0)                         AS reviewed_order_count,
    ROUND(AVG(CAST(min_review_score AS NUMERIC(18, 4))), 3)          AS avg_review_score,
    ROUND(
        CAST(COUNT(*) FILTER (WHERE has_negative_review) AS NUMERIC(18, 4))
        / NULLIF(COUNT(*) FILTER (WHERE review_count > 0), 0), 4
    )                                                                AS negative_review_rate,
    SUM(gross_merchandise_value) FILTER (WHERE is_experience_at_risk) AS gmv_at_risk
FROM marts.mart_order_experience
WHERE is_valid_order
GROUP BY customer_state

-- Question: Which Brazilian states have the worst delivery performance, and
--           what is the average order value and freight burden there?
-- Grain:    one row per customer_state
-- Reads:    marts.mart_geography_delivery
-- Caution:  `promise_padding_days` is published next to `on_time_delivery_rate`
--           because a state can look punctual purely through a longer promise.
--           Ranking on on-time rate alone rewards padding.
SELECT
    customer_state,
    customer_region,
    order_count,
    customer_count,
    gross_merchandise_value,
    average_order_value,
    freight_to_gmv_ratio,
    delivered_order_count,
    late_order_count,
    on_time_delivery_rate,
    avg_actual_delivery_days,
    avg_estimated_delivery_days,
    promise_padding_days,
    avg_seller_handover_days,
    avg_carrier_transit_days,
    avg_review_score,
    negative_review_rate,
    gmv_at_risk
FROM marts.mart_geography_delivery
ORDER BY on_time_delivery_rate ASC NULLS LAST, avg_actual_delivery_days DESC

-- Question: Which sellers generate the most GMV, and what does their customer
--           experience look like at that volume?
-- Grain:    one row per seller_id
-- Reads:    marts.mart_seller_scorecard
-- Note:     GMV, not revenue. See ADR-0004.
SELECT
    seller_id,
    seller_state,
    seller_region,
    order_count,
    item_count,
    gross_merchandise_value,
    average_order_value,
    gmv_share_of_platform,
    freight_to_gmv_ratio,
    on_time_delivery_rate,
    avg_review_score,
    negative_review_rate,
    single_seller_order_count
FROM marts.mart_seller_scorecard
ORDER BY gross_merchandise_value DESC

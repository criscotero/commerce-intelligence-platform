-- Question: Which sellers contribute disproportionately to late deliveries?
-- Grain:    one row per seller_id
-- Reads:    marts.mart_seller_scorecard
-- Method:   "Disproportionate" is defined as carrying a larger share of the
--           platform's late orders than of its GMV. `late_contribution_excess`
--           is that difference. Positive values head the list.
-- Caution:  Delivery outcomes are attributed only over single-seller orders, so
--           sellers who mostly co-ship have thin support here. Read
--           `single_seller_order_count` before acting on a row. This ranks
--           association, not fault: carrier and destination effects are not
--           separated from seller effects by this query.
SELECT
    seller_id,
    seller_state,
    seller_region,
    gross_merchandise_value,
    gmv_share_of_platform,
    single_seller_order_count,
    delivered_order_count,
    late_order_count,
    late_order_share_of_platform,
    late_contribution_excess,
    on_time_delivery_rate,
    avg_delivery_delay_days,
    shipping_limit_breach_rate,
    negative_review_rate,
    gmv_at_risk
FROM marts.mart_seller_scorecard
WHERE delivered_order_count > 0
ORDER BY late_contribution_excess DESC, late_order_count DESC

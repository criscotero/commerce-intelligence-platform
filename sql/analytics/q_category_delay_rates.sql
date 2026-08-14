-- Question: Which product categories suffer the highest delay rates, and what
--           do they cost in freight?
-- Grain:    one row per product_category_name_english
-- Reads:    marts.mart_category_performance
-- Caution:  `late_item_share` (item-weighted) and `late_order_rate`
--           (order-weighted, single-category orders only) answer different
--           questions and can disagree. Both are returned so the disagreement
--           is visible rather than hidden by picking one.
SELECT
    product_category_name_english,
    product_category_name,
    item_count,
    order_count,
    gross_merchandise_value,
    avg_item_price,
    freight_to_gmv_ratio,
    avg_product_weight_g,
    intrastate_share,
    late_item_share,
    single_category_order_count,
    late_order_rate,
    avg_delivery_delay_days,
    avg_review_score,
    negative_review_rate
FROM marts.mart_category_performance
ORDER BY late_item_share DESC NULLS LAST, gross_merchandise_value DESC

-- Question: How much GMV is associated with low-review or late-delivery orders?
-- Grain:    one row (platform total)
-- Reads:    marts.mart_order_experience
-- Caution:  This is EXPOSURE, not loss. The two conditions overlap, so the
--           populations are deduplicated at order level rather than added.
--           Nothing here implies the associated GMV would have been retained
--           under a different delivery outcome.
SELECT
    COUNT(*)                                                            AS order_count,
    SUM(gross_merchandise_value)                                        AS gross_merchandise_value,
    SUM(freight_amount)                                                 AS freight_amount,
    ROUND(SUM(gross_merchandise_value) / NULLIF(COUNT(*), 0), 2)        AS average_order_value,

    COUNT(*) FILTER (WHERE is_late)                                     AS late_order_count,
    SUM(gross_merchandise_value) FILTER (WHERE is_late)                 AS gmv_late_orders,

    COUNT(*) FILTER (WHERE has_negative_review)                         AS negative_review_order_count,
    SUM(gross_merchandise_value) FILTER (WHERE has_negative_review)     AS gmv_negative_review_orders,

    COUNT(*) FILTER (WHERE is_late AND has_negative_review)             AS late_and_negative_order_count,

    COUNT(*) FILTER (WHERE is_experience_at_risk)                       AS at_risk_order_count,
    SUM(gross_merchandise_value) FILTER (WHERE is_experience_at_risk)   AS gmv_at_risk,
    ROUND(
        SUM(gross_merchandise_value) FILTER (WHERE is_experience_at_risk)
        / NULLIF(SUM(gross_merchandise_value), 0), 4
    )                                                                   AS gmv_at_risk_share
FROM marts.mart_order_experience
WHERE is_valid_order

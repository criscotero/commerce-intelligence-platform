/*
@model       mart_delivery_review_relationship
@layer       marts
@grain       one row per delivery_delay_bucket
@description Descriptive contingency table between how late an order was and
             how the customer scored it.

             WHAT THIS IS: a description of co-occurrence in the observed data.
             WHAT THIS IS NOT: evidence that delay *causes* low scores. Late
             orders differ from punctual ones in many unobserved ways - product
             type, seller, distance, season, customer expectation - and the
             dataset contains no experiment, no instrument and no assignment
             mechanism. Any causal reading requires a design this data does not
             support. The column names avoid causal language deliberately.

             Bucket ordering is exposed as `bucket_order` so charts can sort
             correctly without re-deriving the ordering from the label.
@depends_on  marts.mart_order_experience
@test        unique: delivery_delay_bucket
@test        not_null: delivery_delay_bucket, order_count, bucket_order
@test        expression: negative_review_rate IS NULL OR negative_review_rate BETWEEN 0 AND 1
*/
SELECT
    delivery_delay_bucket,
    CASE delivery_delay_bucket
        WHEN 'early_8_plus'   THEN 1
        WHEN 'early_1_7'      THEN 2
        WHEN 'on_promise_day' THEN 3
        WHEN 'late_1_3'       THEN 4
        WHEN 'late_4_7'       THEN 5
        WHEN 'late_8_15'      THEN 6
        WHEN 'late_16_plus'   THEN 7
        ELSE 99
    END                                                              AS bucket_order,

    COUNT(*)                                                         AS order_count,
    COUNT(*) FILTER (WHERE review_count > 0)                         AS reviewed_order_count,
    ROUND(
        CAST(COUNT(*) FILTER (WHERE review_count > 0) AS NUMERIC(18, 4))
        / NULLIF(COUNT(*), 0), 4
    )                                                                AS review_response_rate,

    ROUND(AVG(CAST(min_review_score AS NUMERIC(18, 4))), 3)          AS avg_review_score,
    COUNT(*) FILTER (WHERE min_review_score = 1)                     AS score_1_count,
    COUNT(*) FILTER (WHERE min_review_score = 2)                     AS score_2_count,
    COUNT(*) FILTER (WHERE min_review_score = 3)                     AS score_3_count,
    COUNT(*) FILTER (WHERE min_review_score = 4)                     AS score_4_count,
    COUNT(*) FILTER (WHERE min_review_score = 5)                     AS score_5_count,
    ROUND(
        CAST(COUNT(*) FILTER (WHERE has_negative_review) AS NUMERIC(18, 4))
        / NULLIF(COUNT(*) FILTER (WHERE review_count > 0), 0), 4
    )                                                                AS negative_review_rate,

    ROUND(AVG(CAST(delivery_delay_days AS NUMERIC(18, 4))), 2)       AS avg_delivery_delay_days,
    SUM(gross_merchandise_value)                                     AS gross_merchandise_value,
    ROUND(AVG(gross_merchandise_value), 2)                           AS average_order_value
FROM marts.mart_order_experience
WHERE is_valid_order
GROUP BY delivery_delay_bucket

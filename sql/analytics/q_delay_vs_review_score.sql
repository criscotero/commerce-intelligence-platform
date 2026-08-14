-- Question: How does delivery delay relate to review score?
-- Grain:    one row per delivery_delay_bucket
-- Reads:    marts.mart_delivery_review_relationship
--
-- INTERPRETATION CONTRACT
--   descriptive : the counts and averages below are what the data contains.
--   correlation : any monotone pattern across buckets is an association.
--   prediction  : not attempted here.
--   causal      : NOT supported. This is observational data with no assignment
--                 mechanism; late and punctual orders differ systematically in
--                 distance, category, seller and season. Do not phrase findings
--                 from this query as "delay causes low scores".
SELECT
    delivery_delay_bucket,
    bucket_order,
    order_count,
    reviewed_order_count,
    review_response_rate,
    avg_review_score,
    score_1_count,
    score_2_count,
    score_3_count,
    score_4_count,
    score_5_count,
    negative_review_rate,
    avg_delivery_delay_days,
    gross_merchandise_value,
    average_order_value
FROM marts.mart_delivery_review_relationship
ORDER BY bucket_order

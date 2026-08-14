/*
@model       stg_order_reviews
@layer       staging
@grain       one row per (review_id, order_id)
@description Customer satisfaction responses with Brazilian Portuguese free
             text. `review_id` alone is NOT unique in the published export, so
             the working key is composite. Exact duplicate (review_id, order_id)
             rows are collapsed deterministically, keeping the latest answer.
             Free-text fields are normalised to NULL when blank so that
             "no comment" is distinguishable from "empty string" downstream.
@depends_on  raw.raw_order_reviews
@test        unique: review_id, order_id
@test        not_null: review_id, order_id, review_score, review_creation_date
@test        accepted_values: review_score in (1|2|3|4|5)
@test        expression: review_answer_timestamp >= review_creation_date
*/
WITH typed AS (
    SELECT
        TRIM(review_id)                                              AS review_id,
        TRIM(order_id)                                               AS order_id,
        CAST(NULLIF(TRIM(review_score), '') AS INTEGER)              AS review_score,
        NULLIF(TRIM(review_comment_title), '')                       AS review_comment_title,
        NULLIF(TRIM(review_comment_message), '')                     AS review_comment_message,
        CAST(NULLIF(TRIM(review_creation_date), '') AS TIMESTAMP)    AS review_creation_date,
        CAST(NULLIF(TRIM(review_answer_timestamp), '') AS TIMESTAMP) AS review_answer_timestamp
    FROM raw.raw_order_reviews
),

deduplicated AS (
    SELECT
        typed.*,
        ROW_NUMBER() OVER (
            PARTITION BY review_id, order_id
            ORDER BY review_answer_timestamp DESC, review_score DESC
        ) AS row_rank
    FROM typed
)

SELECT
    review_id,
    order_id,
    review_score,
    review_comment_title,
    review_comment_message,
    review_creation_date,
    review_answer_timestamp,
    CASE WHEN review_comment_message IS NOT NULL THEN TRUE ELSE FALSE END AS has_comment,
    COALESCE(LENGTH(review_comment_message), 0)                           AS comment_length
FROM deduplicated
WHERE row_rank = 1

/*
@model       fact_reviews
@layer       warehouse
@grain       one row per (review_id, order_id)
@description Satisfaction responses joined to the delivery outcome of the order
             they refer to. This is the join that makes the platform's central
             question answerable: it puts a delay measured in days next to a
             score given by the customer who waited those days.

             `sentiment_label` is the star-rating mapping documented in ADR-0005
             (1-2 negative, 3 neutral, 4-5 positive). It is a *modelling
             assumption* about how ratings correspond to sentiment, materialised
             here so the SQL layer and the NLP layer cannot drift apart. It is
             not a model prediction.
@depends_on  staging.stg_order_reviews
@depends_on  warehouse.fact_orders
@test        unique: review_id, order_id
@test        not_null: review_id, order_id, review_score, sentiment_label
@test        relationship: order_id -> warehouse.fact_orders.order_id
@test        accepted_values: review_score in (1|2|3|4|5)
@test        accepted_values: sentiment_label in (negative|neutral|positive)
@test        expression: review_response_days >= 0
*/
SELECT
    reviews.review_id,
    reviews.order_id,
    reviews.review_score,

    CASE
        WHEN reviews.review_score <= 2 THEN 'negative'
        WHEN reviews.review_score  = 3 THEN 'neutral'
        ELSE 'positive'
    END                                                    AS sentiment_label,
    CASE WHEN reviews.review_score <= 2 THEN TRUE ELSE FALSE END AS is_negative_review,

    reviews.review_comment_title,
    reviews.review_comment_message,
    reviews.has_comment,
    reviews.comment_length,

    reviews.review_creation_date,
    reviews.review_answer_timestamp,
    CAST(reviews.review_answer_timestamp AS DATE)
        - CAST(reviews.review_creation_date AS DATE)       AS review_response_days,

    orders.customer_id,
    orders.customer_state,
    orders.customer_region,
    orders.order_status,
    orders.is_valid_order,
    orders.is_delivered,
    orders.is_late,
    orders.order_purchase_date,
    orders.delivery_delay_days,
    orders.delivery_delay_bucket,
    orders.actual_delivery_days,
    orders.estimated_delivery_days,

    -- Days between the delivery and the survey. A review written long before
    -- delivery is about the wait, not the product.
    CAST(reviews.review_creation_date AS DATE) - orders.order_delivered_date
                                                           AS days_from_delivery_to_review
FROM staging.stg_order_reviews AS reviews
INNER JOIN warehouse.fact_orders AS orders
    ON reviews.order_id = orders.order_id

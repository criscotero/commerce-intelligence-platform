/*
@model       mart_seller_category_watchlist
@layer       marts
@grain       one row per (seller_id, product_category_name_english)
@description Answers "which seller/category combinations deserve operational
             investigation" and "which high-GMV segments have poor customer
             experience".

             `investigation_priority` is an explicit, hand-specified ranking
             heuristic, not a learned or statistically validated score. It is
             the product of exposure (GMV share) and observed problem rate, so
             it ranks segments by *how much trade sits behind a problem* rather
             than by problem rate alone - a segment with a 100% late rate over
             two orders is noise, and a 20% late rate over 900 orders is a
             programme of work. `support_flag` marks segments that clear a
             minimum volume; anything below it should be read as anecdote.
@depends_on  warehouse.fact_order_items
@depends_on  marts.mart_order_experience
@test        unique: seller_id, product_category_name_english
@test        not_null: seller_id, product_category_name_english, item_count, gross_merchandise_value
@test        expression: item_count >= 1
@test        expression: late_item_share IS NULL OR late_item_share BETWEEN 0 AND 1
@test        accepted_values: support_flag in (sufficient|thin)
*/
WITH segment AS (
    SELECT
        items.seller_id,
        items.product_category_name_english,
        MIN(items.seller_state)                        AS seller_state,
        COUNT(*)                                       AS item_count,
        COUNT(DISTINCT items.order_id)                 AS order_count,
        SUM(items.item_price)                          AS gross_merchandise_value,
        SUM(items.freight_value)                       AS freight_amount,
        ROUND(SUM(items.freight_value) / NULLIF(SUM(items.item_price), 0), 4)
                                                       AS freight_to_gmv_ratio,
        COUNT(*) FILTER (WHERE items.is_delivered)     AS delivered_item_count,
        ROUND(
            CAST(COUNT(*) FILTER (WHERE items.is_late) AS NUMERIC(18, 4))
            / NULLIF(COUNT(*) FILTER (WHERE items.is_delivered), 0), 4
        )                                              AS late_item_share,
        ROUND(AVG(CAST(items.delivery_delay_days AS NUMERIC(18, 4))), 2)
                                                       AS avg_delivery_delay_days
    FROM warehouse.fact_order_items AS items
    WHERE items.is_valid_order
    GROUP BY items.seller_id, items.product_category_name_english
),

-- Review outcomes attributed only where the order is unambiguously one seller
-- and one category, for the same reason as in mart_seller_scorecard.
attributable AS (
    SELECT DISTINCT
        items.seller_id,
        items.product_category_name_english,
        experience.order_id,
        experience.review_count,
        experience.min_review_score,
        experience.has_negative_review
    FROM marts.mart_order_experience AS experience
    INNER JOIN warehouse.fact_order_items AS items
        ON experience.order_id = items.order_id
    WHERE experience.is_single_seller_order
      AND experience.category_count = 1
      AND experience.is_valid_order
),

reviewed AS (
    SELECT
        seller_id,
        product_category_name_english,
        COUNT(*) FILTER (WHERE review_count > 0)                     AS reviewed_order_count,
        ROUND(AVG(CAST(min_review_score AS NUMERIC(18, 4))), 3)      AS avg_review_score,
        ROUND(
            CAST(COUNT(*) FILTER (WHERE has_negative_review) AS NUMERIC(18, 4))
            / NULLIF(COUNT(*) FILTER (WHERE review_count > 0), 0), 4
        )                                                            AS negative_review_rate
    FROM attributable
    GROUP BY seller_id, product_category_name_english
),

platform AS (
    SELECT SUM(gross_merchandise_value) AS platform_gmv FROM segment
)

SELECT
    segment.seller_id,
    segment.product_category_name_english,
    segment.seller_state,
    segment.item_count,
    segment.order_count,
    segment.gross_merchandise_value,
    segment.freight_amount,
    segment.freight_to_gmv_ratio,
    segment.delivered_item_count,
    segment.late_item_share,
    segment.avg_delivery_delay_days,
    COALESCE(reviewed.reviewed_order_count, 0) AS reviewed_order_count,
    reviewed.avg_review_score,
    reviewed.negative_review_rate,

    ROUND(segment.gross_merchandise_value / NULLIF(platform.platform_gmv, 0), 6)
                                               AS gmv_share_of_platform,

    CASE
        WHEN segment.order_count >= 10 AND segment.delivered_item_count >= 10 THEN 'sufficient'
        ELSE 'thin'
    END                                        AS support_flag,

    -- exposure x problem rate. Problem rate blends lateness with dissatisfaction
    -- when both are observed, and falls back to whichever is available.
    ROUND(
        (segment.gross_merchandise_value / NULLIF(platform.platform_gmv, 0))
        * COALESCE(
              (COALESCE(segment.late_item_share, 0)
               + COALESCE(reviewed.negative_review_rate, segment.late_item_share, 0)) / 2,
              0
          )
        * 1000, 6
    )                                          AS investigation_priority
FROM segment
LEFT JOIN reviewed
    ON segment.seller_id = reviewed.seller_id
   AND segment.product_category_name_english = reviewed.product_category_name_english
CROSS JOIN platform

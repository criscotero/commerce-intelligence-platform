/*
@model       mart_category_performance
@layer       marts
@grain       one row per product_category_name_english
@description Category-level commercial and logistics view answering "which
             product categories suffer the highest delay rates" and "what is the
             freight-to-order ratio by category".

             Two different denominators appear here and they are not
             interchangeable:
               * `late_item_share` is item-weighted - the share of this
                 category's item lines that sat inside a late order. It is the
                 right measure of "how much of this category's volume arrived
                 late".
               * `late_order_rate` is order-weighted over single-category orders
                 only, and is the right measure of "how often an order of this
                 category is late". `single_category_order_count` shows the
                 support behind it.
             Mixing them produces the classic Simpson's-paradox style
             disagreement between two "delay rates" for the same category.
@depends_on  warehouse.fact_order_items
@depends_on  marts.mart_order_experience
@test        unique: product_category_name_english
@test        not_null: product_category_name_english, gross_merchandise_value, item_count
@test        expression: item_count >= 1
@test        expression: late_item_share IS NULL OR late_item_share BETWEEN 0 AND 1
@test        expression: late_order_rate IS NULL OR late_order_rate BETWEEN 0 AND 1
*/
WITH item_level AS (
    SELECT
        product_category_name_english,
        MIN(product_category_name)                     AS product_category_name,
        COUNT(*)                                       AS item_count,
        COUNT(DISTINCT order_id)                       AS order_count,
        COUNT(DISTINCT product_id)                     AS distinct_products,
        COUNT(DISTINCT seller_id)                      AS distinct_sellers,
        SUM(item_price)                                AS gross_merchandise_value,
        SUM(freight_value)                             AS freight_amount,
        ROUND(AVG(item_price), 2)                      AS avg_item_price,
        ROUND(SUM(freight_value) / NULLIF(SUM(item_price), 0), 4) AS freight_to_gmv_ratio,
        ROUND(AVG(CAST(product_weight_g AS NUMERIC(18, 4))), 1)   AS avg_product_weight_g,
        ROUND(
            CAST(COUNT(*) FILTER (WHERE is_late) AS NUMERIC(18, 4))
            / NULLIF(COUNT(*) FILTER (WHERE is_delivered), 0), 4
        )                                              AS late_item_share,
        ROUND(AVG(CAST(delivery_delay_days AS NUMERIC(18, 4))), 2) AS avg_delivery_delay_days,
        ROUND(
            CAST(COUNT(*) FILTER (WHERE is_intrastate_shipment) AS NUMERIC(18, 4))
            / NULLIF(COUNT(*), 0), 4
        )                                              AS intrastate_share
    FROM warehouse.fact_order_items
    WHERE is_valid_order
    GROUP BY product_category_name_english
),

-- Orders whose entire basket is one category: the population where an
-- order-level outcome belongs unambiguously to that category.
single_category_orders AS (
    SELECT DISTINCT
        items.product_category_name_english,
        experience.order_id,
        experience.is_delivered,
        experience.is_late,
        experience.review_count,
        experience.min_review_score,
        experience.has_negative_review,
        experience.gross_merchandise_value AS order_gmv
    FROM marts.mart_order_experience AS experience
    INNER JOIN warehouse.fact_order_items AS items
        ON experience.order_id = items.order_id
    WHERE experience.category_count = 1
      AND experience.is_valid_order
),

order_level AS (
    SELECT
        product_category_name_english,
        COUNT(*)                                                   AS single_category_order_count,
        ROUND(
            CAST(COUNT(*) FILTER (WHERE is_late) AS NUMERIC(18, 4))
            / NULLIF(COUNT(*) FILTER (WHERE is_delivered), 0), 4
        )                                                          AS late_order_rate,
        ROUND(AVG(CAST(min_review_score AS NUMERIC(18, 4))), 3)    AS avg_review_score,
        ROUND(
            CAST(COUNT(*) FILTER (WHERE has_negative_review) AS NUMERIC(18, 4))
            / NULLIF(COUNT(*) FILTER (WHERE review_count > 0), 0), 4
        )                                                          AS negative_review_rate,
        SUM(order_gmv) FILTER (WHERE is_late OR has_negative_review) AS gmv_at_risk
    FROM single_category_orders
    GROUP BY product_category_name_english
)

SELECT
    item_level.product_category_name_english,
    item_level.product_category_name,
    item_level.item_count,
    item_level.order_count,
    item_level.distinct_products,
    item_level.distinct_sellers,
    item_level.gross_merchandise_value,
    item_level.freight_amount,
    item_level.avg_item_price,
    item_level.freight_to_gmv_ratio,
    item_level.avg_product_weight_g,
    item_level.intrastate_share,
    item_level.late_item_share,
    item_level.avg_delivery_delay_days,
    COALESCE(order_level.single_category_order_count, 0) AS single_category_order_count,
    order_level.late_order_rate,
    order_level.avg_review_score,
    order_level.negative_review_rate,
    COALESCE(order_level.gmv_at_risk, 0)                 AS gmv_at_risk
FROM item_level
LEFT JOIN order_level
    ON item_level.product_category_name_english = order_level.product_category_name_english

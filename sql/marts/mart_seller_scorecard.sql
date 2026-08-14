/*
@model       mart_seller_scorecard
@layer       marts
@grain       one row per seller_id
@description Operational scorecard answering "which sellers generate the most
             GMV" and "which sellers contribute disproportionately to late
             deliveries" from a single table.

             ATTRIBUTION CAVEAT, and it is a real one. Delivery outcomes and
             reviews exist at *order* grain, but an order can contain items from
             several sellers. Attributing a late delivery to every seller on the
             order would blame sellers for a co-shipper's failure. This model
             therefore reports two populations side by side:
               * commercial measures over all of a seller's item lines;
               * delivery and review measures over single-seller orders only,
                 with `single_seller_order_count` published so the reader can
                 judge how much of the seller's activity that covers.
             `late_order_share_of_platform` is the seller's share of all late
             single-seller orders, which is what "disproportionate" means here:
             compare it with `gmv_share_of_platform`.
@depends_on  warehouse.fact_order_items
@depends_on  warehouse.dim_seller
@depends_on  marts.mart_order_experience
@test        unique: seller_id
@test        not_null: seller_id, seller_state, gross_merchandise_value, order_count
@test        relationship: seller_id -> warehouse.dim_seller.seller_id
@test        expression: order_count >= 1
@test        expression: single_seller_order_count <= order_count
@test        expression: on_time_delivery_rate IS NULL OR on_time_delivery_rate BETWEEN 0 AND 1
*/
WITH commercial AS (
    SELECT
        seller_id,
        COUNT(DISTINCT order_id)                       AS order_count,
        COUNT(*)                                       AS item_count,
        COUNT(DISTINCT product_id)                     AS distinct_products_sold,
        COUNT(DISTINCT customer_state)                 AS states_served,
        SUM(item_price)                                AS gross_merchandise_value,
        SUM(freight_value)                             AS freight_amount,
        ROUND(SUM(freight_value) / NULLIF(SUM(item_price), 0), 4) AS freight_to_gmv_ratio,
        ROUND(SUM(item_price) / NULLIF(COUNT(DISTINCT order_id), 0), 2) AS average_order_value,
        MIN(order_purchase_date)                       AS first_order_date,
        MAX(order_purchase_date)                       AS last_order_date,
        ROUND(
            CAST(COUNT(*) FILTER (WHERE is_shipping_limit_breach) AS NUMERIC(18, 4))
            / NULLIF(COUNT(*) FILTER (WHERE is_shipping_limit_breach IS NOT NULL), 0), 4
        )                                              AS shipping_limit_breach_rate
    FROM warehouse.fact_order_items
    WHERE is_valid_order
    GROUP BY seller_id
),

-- Single-seller orders: the only population where an order-level outcome can
-- be attributed to one seller without contamination.
attributable_orders AS (
    SELECT DISTINCT
        items.seller_id,
        experience.order_id,
        experience.is_delivered,
        experience.is_late,
        experience.delivery_delay_days,
        experience.review_count,
        experience.min_review_score,
        experience.has_negative_review,
        experience.gross_merchandise_value
    FROM marts.mart_order_experience AS experience
    INNER JOIN warehouse.fact_order_items AS items
        ON experience.order_id = items.order_id
    WHERE experience.is_single_seller_order
      AND experience.is_valid_order
),

operational AS (
    SELECT
        seller_id,
        COUNT(*)                                                        AS single_seller_order_count,
        COUNT(*) FILTER (WHERE is_delivered)                            AS delivered_order_count,
        COUNT(*) FILTER (WHERE is_late)                                 AS late_order_count,
        ROUND(
            CAST(COUNT(*) FILTER (WHERE is_delivered AND NOT is_late) AS NUMERIC(18, 4))
            / NULLIF(COUNT(*) FILTER (WHERE is_delivered), 0), 4
        )                                                               AS on_time_delivery_rate,
        ROUND(AVG(CAST(delivery_delay_days AS NUMERIC(18, 4))), 2)      AS avg_delivery_delay_days,
        COUNT(*) FILTER (WHERE review_count > 0)                        AS reviewed_order_count,
        ROUND(AVG(CAST(min_review_score AS NUMERIC(18, 4))), 3)         AS avg_review_score,
        ROUND(
            CAST(COUNT(*) FILTER (WHERE has_negative_review) AS NUMERIC(18, 4))
            / NULLIF(COUNT(*) FILTER (WHERE review_count > 0), 0), 4
        )                                                               AS negative_review_rate,
        SUM(gross_merchandise_value) FILTER (WHERE is_late OR has_negative_review)
                                                                        AS gmv_at_risk
    FROM attributable_orders
    GROUP BY seller_id
),

platform AS (
    SELECT
        (SELECT SUM(gross_merchandise_value) FROM commercial) AS platform_gmv,
        (SELECT SUM(late_order_count) FROM operational)       AS platform_late_orders
)

SELECT
    commercial.seller_id,
    seller.seller_state,
    seller.seller_city,
    seller.seller_region,

    commercial.order_count,
    commercial.item_count,
    commercial.distinct_products_sold,
    commercial.states_served,
    commercial.gross_merchandise_value,
    commercial.freight_amount,
    commercial.freight_to_gmv_ratio,
    commercial.average_order_value,
    commercial.first_order_date,
    commercial.last_order_date,
    commercial.shipping_limit_breach_rate,

    COALESCE(operational.single_seller_order_count, 0) AS single_seller_order_count,
    COALESCE(operational.delivered_order_count, 0)     AS delivered_order_count,
    COALESCE(operational.late_order_count, 0)          AS late_order_count,
    operational.on_time_delivery_rate,
    operational.avg_delivery_delay_days,
    COALESCE(operational.reviewed_order_count, 0)      AS reviewed_order_count,
    operational.avg_review_score,
    operational.negative_review_rate,
    COALESCE(operational.gmv_at_risk, 0)               AS gmv_at_risk,

    ROUND(
        commercial.gross_merchandise_value / NULLIF(platform.platform_gmv, 0), 6
    )                                                  AS gmv_share_of_platform,
    ROUND(
        CAST(COALESCE(operational.late_order_count, 0) AS NUMERIC(18, 6))
        / NULLIF(platform.platform_late_orders, 0), 6
    )                                                  AS late_order_share_of_platform,

    -- Positive = the seller carries more of the platform's lateness than of its
    -- trade. A ranking aid for investigation, not a causal finding.
    ROUND(
        CAST(COALESCE(operational.late_order_count, 0) AS NUMERIC(18, 6))
            / NULLIF(platform.platform_late_orders, 0)
        - commercial.gross_merchandise_value / NULLIF(platform.platform_gmv, 0), 6
    )                                                  AS late_contribution_excess
FROM commercial
INNER JOIN warehouse.dim_seller AS seller
    ON commercial.seller_id = seller.seller_id
LEFT JOIN operational
    ON commercial.seller_id = operational.seller_id
CROSS JOIN platform

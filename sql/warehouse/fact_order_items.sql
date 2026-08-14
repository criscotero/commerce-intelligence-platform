/*
@model       fact_order_items
@layer       warehouse
@grain       one row per (order_id, order_item_id)
@description The monetary fact of the platform. `item_price` and
             `freight_value` are additive at THIS grain and only at this grain.
             Order-level attributes (status, delivery dates, customer state) are
             denormalised in from fact_orders, which is safe because that join
             is many-to-one. Nothing that is one-to-many against an order -
             payments, reviews - may be joined here; those are aggregated to
             order grain in the mart layer instead.

             `is_shipping_limit_breach` compares the seller's contractual
             handover deadline with the actual carrier handover, which is the
             one fulfilment failure in this dataset attributable to the seller
             rather than to the carrier.
@depends_on  staging.stg_order_items
@depends_on  warehouse.fact_orders
@depends_on  warehouse.dim_product
@depends_on  warehouse.dim_seller
@test        unique: order_id, order_item_id
@test        not_null: order_id, order_item_id, product_id, seller_id, item_price, freight_value
@test        relationship: order_id -> warehouse.fact_orders.order_id
@test        relationship: product_id -> warehouse.dim_product.product_id
@test        relationship: seller_id -> warehouse.dim_seller.seller_id
@test        expression: item_price >= 0 AND freight_value >= 0
@test        expression: item_total_value = item_price + freight_value
*/
SELECT
    items.order_id,
    items.order_item_id,
    items.product_id,
    items.seller_id,

    orders.customer_id,
    orders.customer_unique_id,
    orders.customer_state,
    orders.customer_region,
    orders.order_status,
    orders.is_valid_order,
    orders.is_delivered,
    orders.is_late,
    orders.order_purchase_date,
    orders.delivery_delay_days,
    orders.delivery_delay_bucket,

    product.product_category_name,
    product.product_category_name_english,
    product.product_weight_g,
    product.product_volume_cm3,

    seller.seller_state,
    seller.seller_region,

    items.item_price,
    items.freight_value,
    items.item_price + items.freight_value                      AS item_total_value,
    ROUND(items.freight_value / NULLIF(items.item_price, 0), 4) AS item_freight_ratio,

    items.shipping_limit_date,
    CASE
        WHEN orders.order_delivered_carrier_date IS NULL THEN NULL
        WHEN orders.order_delivered_carrier_date > items.shipping_limit_date THEN TRUE
        ELSE FALSE
    END AS is_shipping_limit_breach,

    -- Cross-state shipments are the structural driver of Brazilian delivery
    -- times; flagging it here keeps the logistics analyses one predicate away.
    CASE
        WHEN seller.seller_state = orders.customer_state THEN TRUE ELSE FALSE
    END AS is_intrastate_shipment
FROM staging.stg_order_items AS items
INNER JOIN warehouse.fact_orders AS orders
    ON items.order_id = orders.order_id
INNER JOIN warehouse.dim_product AS product
    ON items.product_id = product.product_id
INNER JOIN warehouse.dim_seller AS seller
    ON items.seller_id = seller.seller_id

/*
@model       stg_order_items
@layer       staging
@grain       one row per (order_id, order_item_id)
@description Item lines. `order_item_id` is a 1..n sequence *within* an order,
             not a global identifier, so the key is composite and joining on it
             alone would cross-join unrelated orders. This is the only source of
             `price` and `freight_value`: every GMV and freight figure in the
             platform ultimately resolves to this grain.
@depends_on  raw.raw_order_items
@test        unique: order_id, order_item_id
@test        not_null: order_id, order_item_id, product_id, seller_id, item_price, freight_value
@test        expression: item_price >= 0 AND freight_value >= 0
@test        expression: order_item_id >= 1
*/
SELECT
    TRIM(order_id)                                                AS order_id,
    CAST(NULLIF(TRIM(order_item_id), '') AS INTEGER)              AS order_item_id,
    TRIM(product_id)                                              AS product_id,
    TRIM(seller_id)                                               AS seller_id,
    CAST(NULLIF(TRIM(shipping_limit_date), '') AS TIMESTAMP)      AS shipping_limit_date,
    CAST(NULLIF(TRIM(price), '') AS NUMERIC(12, 2))               AS item_price,
    CAST(NULLIF(TRIM(freight_value), '') AS NUMERIC(12, 2))       AS freight_value
FROM raw.raw_order_items

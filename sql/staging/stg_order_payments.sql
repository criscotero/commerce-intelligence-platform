/*
@model       stg_order_payments
@layer       staging
@grain       one row per (order_id, payment_sequential)
@description Payment transactions. An order settled with a voucher plus a card
             has two rows here. This model must never be joined directly to
             stg_order_items: orders with i items and p payments would produce
             i*p rows and multiply both GMV and payment value. Payment figures
             are always aggregated to order grain first.
@depends_on  raw.raw_order_payments
@test        unique: order_id, payment_sequential
@test        not_null: order_id, payment_sequential, payment_type, payment_value
@test        accepted_values: payment_type in (credit_card|boleto|voucher|debit_card|not_defined)
@test        expression: payment_value >= 0
@test        expression: payment_installments >= 0
*/
SELECT
    TRIM(order_id)                                            AS order_id,
    CAST(NULLIF(TRIM(payment_sequential), '') AS INTEGER)     AS payment_sequential,
    LOWER(TRIM(payment_type))                                 AS payment_type,
    CAST(NULLIF(TRIM(payment_installments), '') AS INTEGER)   AS payment_installments,
    CAST(NULLIF(TRIM(payment_value), '') AS NUMERIC(12, 2))   AS payment_value
FROM raw.raw_order_payments

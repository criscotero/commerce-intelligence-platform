/*
@model       fact_payments
@layer       warehouse
@grain       one row per (order_id, payment_sequential)
@description Payment transactions. `payment_value` is additive only at this
             grain. Summing it after any join to item lines multiplies it by the
             item count; that specific defect is covered by a dedicated
             regression test (tests/unit/test_fan_out.py).

             Note that SUM(payment_value) does not equal GMV: it includes
             freight, excludes nothing for vouchers, and a small number of
             orders have no payment row at all.
@depends_on  staging.stg_order_payments
@depends_on  warehouse.fact_orders
@test        unique: order_id, payment_sequential
@test        not_null: order_id, payment_sequential, payment_type, payment_value
@test        relationship: order_id -> warehouse.fact_orders.order_id
@test        accepted_values: payment_type in (credit_card|boleto|voucher|debit_card|not_defined)
@test        expression: payment_value >= 0
*/
SELECT
    payments.order_id,
    payments.payment_sequential,
    payments.payment_type,
    payments.payment_installments,
    payments.payment_value,

    orders.customer_id,
    orders.customer_state,
    orders.order_status,
    orders.is_valid_order,
    orders.order_purchase_date,

    CASE WHEN payments.payment_installments > 1 THEN TRUE ELSE FALSE END AS is_installment_payment,
    CASE WHEN payments.payment_value = 0 THEN TRUE ELSE FALSE END        AS is_zero_value_payment
FROM staging.stg_order_payments AS payments
INNER JOIN warehouse.fact_orders AS orders
    ON payments.order_id = orders.order_id

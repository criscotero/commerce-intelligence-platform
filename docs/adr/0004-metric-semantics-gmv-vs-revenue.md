# ADR-0004: Metric semantics — GMV, payment value, and the word "revenue"

* **Status:** Accepted
* **Date:** 2026-08-11

## Context

The obvious headline metric for an e-commerce dataset is "revenue". The Olist
export does not contain it, and using the word anyway is the single most
consequential accuracy failure available in this project — it is the number a
reader is most likely to lift out of context and put in front of someone else.

What the dataset actually contains:

| Available | Not available |
| --- | --- |
| `order_items.price` — item value charged to the customer | commission / take rate |
| `order_items.freight_value` — freight charged to the customer | taxes (ICMS, ISS, PIS/COFINS) |
| `order_payments.payment_value` — settled payment transactions | refunds, returns, chargebacks |
| | discounts and promotional funding |
| | freight *cost* incurred |
| | payment processing fees |

Olist is a marketplace. Its recognised revenue is a commission on these
transactions, at a rate the dataset does not record. The gap between "goods sold
through the platform" and "money the company recognises" is not a rounding
difference — it is roughly an order of magnitude.

## Decision

**The word "revenue" does not appear as a metric name anywhere in this
platform.** Three distinct quantities are published under their own names.

### `gmv` — Gross Merchandise Value

`SUM(item_price)` at `fact_order_items` grain, excluding freight. The customer-
facing value of goods sold. Gross of returns, because no return data exists.

### `payment_value`

`SUM(payment_value)` at `fact_payments` grain. What customers actually settled,
*including* freight. It is not GMV: it includes freight, includes voucher
settlements, and a small number of orders have no payment row at all.

`test_gmv_and_payment_value_are_different_numbers` asserts they cannot be used
interchangeably.

### `gmv_at_risk` — exposure, not loss

GMV of orders that were delivered late **or** reviewed at 1–2 stars,
deduplicated at order level because the two conditions overlap.

This one needs the most care. It quantifies *how much trade co-occurs with a bad
experience*. It says nothing about how much of that trade would have been
retained under a better outcome — that would require a counterfactual this
observational dataset cannot supply. Calling it "revenue lost to late delivery"
would be wrong twice over: wrong about revenue, and wrong about causality.

The metric contract, the report, the CLI and the API all state this.

## Supporting rules

1. **Every metric declares its grain.** `configs/metrics.yml` is the single
   definition; `docs/metrics/catalog.md` is its prose rendering.
2. **Ratios are ratios of sums, never means of ratios.** AOV is
   `SUM(gmv)/COUNT(DISTINCT order_id)`; freight-to-order is
   `SUM(freight)/SUM(price)`. The alternative weights every order equally
   regardless of size and produces a different, usually larger, number.
   `test_freight_to_order_ratio_is_ratio_of_sums` asserts the two differ, so the
   choice cannot be made accidentally.
3. **Scope is always stated.** `KpiSummary.scope` is `valid_orders` or
   `all_orders`. A GMV figure without its filter is not a figure.
4. **Money metrics must publish their limitations.**
   `test_monetary_metrics_document_their_limitations` fails the build otherwise.
5. **No currency adjustment.** Values are nominal BRL, 2016–2018, unadjusted for
   inflation. Brazilian IPCA over that window was material; year-on-year
   comparisons in nominal terms overstate growth.

## Consequences

* Headline numbers are less impressive than a "revenue" figure would be, and
  correct.
* A reviewer who wants a revenue estimate can apply a take-rate assumption on
  top of GMV — explicitly, as their own assumption, which is where it belongs.
* Any future metric using the word "revenue" needs to supersede this ADR first.

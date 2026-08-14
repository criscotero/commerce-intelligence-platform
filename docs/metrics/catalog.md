# Metrics catalog

Prose rendering of `configs/metrics.yml`, which is the machine-readable
authority — the API serves it at `/metrics/catalog` and the CLI prints it with
`commerce metrics catalog`. If this file and the YAML disagree, the YAML is right.

Each entry gives: **name · business definition · technical definition · grain ·
SQL source · edge cases · known limitations.**

> **Terminology.** The word *revenue* does not appear as a metric name anywhere
> in this platform. Olist's recognised revenue is a commission at a rate the
> dataset does not record. See [ADR-0004](../adr/0004-metric-semantics-gmv-vs-revenue.md).

---

## Shared filters

Defined once so that "valid order" means one thing everywhere.

| Filter | Predicate | Purpose |
| --- | --- | --- |
| `valid_order` | `order_status NOT IN ('canceled','unavailable')` | Commercially completed or in-flight orders. |
| `delivered_order` | `order_status = 'delivered' AND order_delivered_customer_date IS NOT NULL` | Orders with a confirmed physical delivery. |
| `reviewed_order` | `review_count > 0` | Orders with at least one survey response. |

Every published figure states its scope (`KpiSummary.scope`). A GMV figure
without its filter is not a figure.

---

# Commercial

## `gmv` — Gross Merchandise Value

* **Business definition:** total customer-facing value of goods sold, excluding
  freight. Marketplace transaction volume, **not** Olist's recognised revenue.
* **Technical definition:** `SUM(item_price)`
* **Grain:** `fact_order_items`
* **SQL source:** `warehouse.fact_order_items` → `marts.mart_order_experience.gross_merchandise_value`
* **Unit:** BRL
* **Edge cases:**
  * Canceled and unavailable orders still have item rows; the default
    `valid_order` filter excludes them. Unfiltered GMV is ~1.5% higher.
  * Freight is deliberately excluded — see `freight_value`.
* **Known limitations:**
  * No refunds or returns are recorded, so this is gross of returns.
  * No currency field; nominal BRL 2016–2018, not inflation-adjusted. Brazilian
    IPCA over the window was material, so nominal year-on-year growth is
    overstated.
  * Contains no commission, tax, discount or chargeback information.

## `payment_value` — Total Payment Value

* **Business definition:** total value of payment transactions customers actually
  settled, including freight and instalment structure.
* **Technical definition:** `SUM(payment_value)`
* **Grain:** `fact_payments`
* **SQL source:** `warehouse.fact_payments`
* **Edge cases:**
  * An order may have several payment rows; summing after joining to item lines
    multiplies this figure. Covered by `tests/unit/test_fan_out.py`.
  * Some orders have no payment row at all.
* **Known limitations:** **not equal to GMV.** Reporting them interchangeably is
  a defect, and a test asserts they differ.

## `order_count` — Orders

* **Technical definition:** `COUNT(DISTINCT order_id)`
* **Grain:** `fact_orders`
* **Edge cases:** must be `COUNT(DISTINCT ...)` whenever the query touches an
  item- or payment-level model, otherwise it counts lines, not orders.

## `average_order_value` — AOV

* **Business definition:** average merchandise value per order, excluding freight.
* **Technical definition:** `SUM(item_price) / COUNT(DISTINCT order_id)`
* **Grain:** derived
* **Edge cases:**
  * **Ratio of sums, never a mean of per-order averages.** The two differ
    whenever order sizes vary; the alternative weights a R$ 20 order equally
    with a R$ 2,000 one.
  * Undefined (NULL, not 0) when the order count is zero.

## `freight_value` — Freight Charged

* **Technical definition:** `SUM(freight_value)`
* **Grain:** `fact_order_items`
* **Known limitations:** this is freight **charged to the customer**, not freight
  **cost incurred**. The dataset holds no carrier cost, so freight margin cannot
  be computed from it.

## `freight_to_order_ratio` — Freight-to-Order Ratio

* **Business definition:** share of merchandise value represented by freight
  charges. A structural indicator of logistics burden by geography, category and
  seller.
* **Technical definition:** `SUM(freight_value) / NULLIF(SUM(item_price), 0)`
* **Grain:** derived
* **Edge cases:**
  * The `NULLIF` guard is mandatory — zero-price item lines exist.
  * Ratio of sums, not mean of per-line ratios. Per-line ratios are dominated by
    cheap heavy items and are not comparable across segments.

---

# Logistics

## `estimated_delivery_days` — Promised Delivery Duration

* **Technical definition:** `DATE(order_estimated_delivery_date) − DATE(order_purchase_timestamp)`
* **Grain:** `fact_orders`
* **Edge cases:** compared at date granularity — the promise was a date, so
  sub-day precision would be invented.

## `actual_delivery_days` — Actual Delivery Duration

* **Technical definition:** `DATE(order_delivered_customer_date) − DATE(order_purchase_timestamp)`
* **Grain:** `fact_orders`
* **Edge cases:** NULL for orders never delivered. Excluded from averages, not
  zero-filled.

## `delivery_delay_days` — Delivery Delay

* **Business definition:** days late against the promise. Defined only for
  delivered orders with a recorded delivery date.
* **Technical definition:** `DATE(order_delivered_customer_date) − DATE(order_estimated_delivery_date)`
* **Grain:** `fact_orders`
* **Edge cases:**
  * **Sign convention is load-bearing:** positive = late, negative = early,
    0 = met the promise. Flipping it inverts every conclusion in the platform.
  * Undelivered orders are NULL. Treating NULL as 0 would make missing
    deliveries masquerade as punctual ones.

## `on_time_delivery_rate`

* **Business definition:** share of *delivered* orders that arrived on or before
  the promised date.
* **Technical definition:** `COUNT(*) FILTER (WHERE delivery_delay_days <= 0) / NULLIF(COUNT(*), 0)`
  over delivered orders
* **Grain:** derived
* **Edge cases:**
  * Delay of exactly 0 counts as on time.
  * Denominator is **delivered orders only**. Including undelivered orders
    measures something different and must be labelled as such.
* **Known limitations:** measures performance against the promise shown to the
  customer, which the marketplace may have padded. A high rate does not by
  itself mean fast delivery — read it beside `promise_padding_days`.

## `late_delivery_rate`

`1 − on_time_delivery_rate`, same denominator.

---

# Experience

## `review_score` — Average Review Score

* **Technical definition:** `AVG(review_score)`
* **Grain:** `fact_reviews`
* **Edge cases:**
  * Orders can carry more than one review. Averaging at order level first and at
    segment level second gives a different number than a flat mean; **the
    contract is the flat mean over review rows**, stated explicitly.
  * Response is voluntary, so scores are a self-selected sample.

## `negative_review_rate`

* **Technical definition:** `COUNT(*) FILTER (WHERE review_score <= 2) / NULLIF(COUNT(*), 0)`
* **Grain:** derived
* **Edge cases:** the 1-2 / 3 / 4-5 cut is a modelling assumption shared with the
  NLP label mapping (ADR-0005). Changing one without the other desynchronises
  them; a test asserts they agree.

## `review_response_days`

`DATE(review_answer_timestamp) − DATE(review_creation_date)`, at `fact_reviews`
grain.

---

# Exposure

## `gmv_at_risk` — GMV Associated With Poor Experience

* **Business definition:** merchandise value of orders that were delivered late
  **or** reviewed at 1–2 stars. An exposure measure for prioritisation: it
  quantifies how much trade is *associated with* a bad experience.
* **Technical definition:** `SUM(item_price)` over orders where
  `is_late OR min_review_score <= 2`
* **Grain:** derived, `marts.mart_order_experience`
* **Edge cases:** the two conditions overlap; the metric deduplicates at order
  level rather than summing the two populations. A test asserts
  `at_risk < late + negative`.
* **Known limitations:**
  * **Association only.** This is not churn, not lost revenue, and not a
    counterfactual. Presenting it as "revenue lost to late delivery" is a misuse
    — wrong about revenue *and* wrong about causality.
  * Establishing what would have been retained under a better outcome requires a
    design this observational dataset cannot support.

---

## Metric governance

| Rule | Enforcement |
| --- | --- |
| Every metric declares grain, source model and unit | Pydantic model in `services/metrics.py` |
| Money metrics must publish limitations | `test_monetary_metrics_document_their_limitations` |
| `gmv` must not claim accounting revenue | `test_gmv_contract_does_not_claim_accounting_revenue` |
| All required KPIs have a contract | `test_metric_catalog_covers_every_required_kpi` |
| Computed values match hand-derived totals | `tests/unit/test_metrics.py` against `tests/fixtures/README.md` |
| Ratios are ratios of sums | `test_freight_to_order_ratio_is_ratio_of_sums` asserts the mean-of-ratios differs |

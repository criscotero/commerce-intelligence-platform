# Warehouse data dictionary

Derived fields and their exact definitions. Source fields are in
[`sources.md`](sources.md); grains are summarised in
[`../architecture/erd.md`](../architecture/erd.md).

---

## `warehouse.fact_orders`

Grain: **one row per `order_id`**. Carries no monetary column, deliberately
(ADR-0003 §1).

| Field | Definition | Notes |
| --- | --- | --- |
| `is_valid_order` | `order_status NOT IN ('canceled','unavailable')` | The shared `valid_order` filter. |
| `is_delivered` | `order_status = 'delivered' AND order_delivered_customer_date IS NOT NULL` | Both conditions required — status alone is not enough. |
| `order_purchase_date` | `CAST(order_purchase_timestamp AS DATE)` | |
| `order_delivered_date` | `CAST(order_delivered_customer_date AS DATE)` | |
| `estimated_delivery_days` | `order_estimated_delivery_date − order_purchase_date` | The promise, in days. |
| `actual_delivery_days` | `order_delivered_date − order_purchase_date` | NULL when undelivered. |
| `delivery_delay_days` | `order_delivered_date − order_estimated_delivery_date` | **Positive = late, negative = early, 0 = met the promise.** NULL — never 0 — when undelivered. Treating NULL as 0 would make missing deliveries look punctual. |
| `seller_handover_days` | `carrier_handover_date − order_purchase_date` | Seller-side fulfilment speed. |
| `carrier_transit_days` | `order_delivered_date − carrier_handover_date` | Carrier-side transit. Together these split responsibility. |
| `is_late` | delivered **and** `delivery_delay_days > 0` | FALSE for undelivered orders. |
| `is_on_time` | delivered **and** `delivery_delay_days <= 0` | Arriving *on* the promised day counts as on time. |
| `delivery_delay_bucket` | see below | |
| `has_missing_delivery_timestamp` | `status = 'delivered'` but no timestamp | A visibility flag, not a filter. |

### Delay buckets

| Bucket | Range (days) |
| --- | --- |
| `early_8_plus` | ≤ −8 |
| `early_1_7` | −7 … −1 |
| `on_promise_day` | 0 |
| `late_1_3` | 1 … 3 |
| `late_4_7` | 4 … 7 |
| `late_8_15` | 8 … 15 |
| `late_16_plus` | ≥ 16 |
| `not_delivered` | delay is NULL |

---

## `warehouse.fact_order_items`

Grain: **one row per `(order_id, order_item_id)`**. `item_price` and
`freight_value` are additive **here and only here**.

| Field | Definition | Notes |
| --- | --- | --- |
| `item_price` | `price`, `NUMERIC(12,2)` | |
| `freight_value` | `freight_value`, `NUMERIC(12,2)` | Charged, not incurred. |
| `item_total_value` | `item_price + freight_value` | |
| `item_freight_ratio` | `ROUND(freight_value / NULLIF(item_price, 0), 4)` | Per-line. Do **not** average these to get a segment ratio — use ratio of sums. |
| `is_shipping_limit_breach` | `order_delivered_carrier_date > shipping_limit_date` | NULL when no handover recorded. The one fulfilment failure attributable to the *seller* rather than the carrier. |
| `is_intrastate_shipment` | `seller_state = customer_state` | Structural driver of Brazilian delivery time. |

Order-level attributes (status, delay, customer state) are denormalised in from
`fact_orders` — safe, because that join is many-to-one.

---

## `warehouse.fact_payments`

Grain: **one row per `(order_id, payment_sequential)`**. `payment_value` is
additive here and only here.

| Field | Definition |
| --- | --- |
| `is_installment_payment` | `payment_installments > 1` |
| `is_zero_value_payment` | `payment_value = 0` (voucher-covered) |

`SUM(payment_value) ≠ GMV`: it includes freight, and some orders have no payment
row.

---

## `warehouse.fact_reviews`

Grain: **one row per `(review_id, order_id)`**.

| Field | Definition | Notes |
| --- | --- | --- |
| `sentiment_label` | 1-2 → `negative`, 3 → `neutral`, 4-5 → `positive` | **A modelling assumption** (ADR-0005), materialised so SQL and NLP cannot drift. **Not a model prediction.** |
| `is_negative_review` | `review_score <= 2` | Same cut as `negative_review_rate`. |
| `has_comment` | free text present | ~42% of real reviews. |
| `comment_length` | characters | |
| `review_response_days` | `review_answer_timestamp − review_creation_date` | Survey latency. |
| `days_from_delivery_to_review` | `review_creation_date − order_delivered_date` | A review written before delivery is about the wait, not the product. |
| `delivery_delay_days`, `delivery_delay_bucket`, `is_late` | joined from `fact_orders` | **The central link of the whole platform.** |

---

## `warehouse.dim_customer`

Grain: **one row per `customer_id`** (order-scoped). `customer_unique_id` is the
person key and is carried as an attribute. `customer_region` is the IBGE
five-region grouping.

## `warehouse.dim_geography`

Grain: **one row per `zip_code_prefix`**, built from prefixes that actually occur
in customers or sellers.

| Field | Definition |
| --- | --- |
| `city` | Modal spelling, alphabetical tie-break for determinism |
| `region` | `Norte` / `Nordeste` / `Centro-Oeste` / `Sudeste` / `Sul` (IBGE) |
| `latitude`, `longitude` | Mean of in-bounds coordinates for the prefix |
| `has_coordinates` | FALSE where geolocation has no sample — kept, not dropped |
| `coordinate_sample_points` | How many points backed the centroid |

## `warehouse.dim_category`

Grain: **one row per Portuguese slug**.

| Field | Definition |
| --- | --- |
| `product_category_name_english` | Translation, falling back to the Portuguese slug |
| `is_translated` | FALSE where no translation row exists |
| `is_missing_at_source` | TRUE for the reserved `sem_categoria` member |

## `warehouse.dim_product`

Grain: **one row per `product_id`**. `product_volume_cm3` = length × height ×
width, NULL if any dimension is missing.

## `warehouse.dim_date`

Grain: **one row per calendar date**, spanning the loaded period.
`year_month` is an integer `YYYYMM` (e.g. `201709`) — portable across both
engines without date formatting functions.

---

## `marts.mart_order_experience`

Grain: **one row per `order_id`**. The convergence model.

| Field | Definition | Notes |
| --- | --- | --- |
| `gross_merchandise_value` | `SUM(item_price)` per order | COALESCE 0 — an order with no items has zero value. |
| `freight_amount` | `SUM(freight_value)` per order | |
| `payment_amount` | `SUM(payment_value)` per order | **NULL, not 0**, when no payment row — absence means unknown. |
| `freight_to_order_ratio` | `freight_amount / NULLIF(gmv, 0)` | |
| `item_count`, `seller_count`, `product_count`, `category_count` | Distinct counts per order | |
| `is_single_seller_order` | `seller_count = 1` | Gates seller-level outcome attribution. |
| `primary_payment_type` | Instrument settling the largest share | Deterministic tie-break. |
| `review_count`, `min_review_score`, `avg_review_score` | Per order | NULL when unreviewed. |
| `has_negative_review` | Any review ≤ 2 stars | |
| `is_experience_at_risk` | `is_late OR has_negative_review` | **Exposure flag.** Deduplicated at order level — the two populations overlap. |

## `marts.mart_seller_scorecard`

Grain: **one row per `seller_id`**.

| Field | Definition | Notes |
| --- | --- | --- |
| `gross_merchandise_value`, `order_count`, `item_count` | Over **all** item lines | Commercial scope. |
| `single_seller_order_count` | Denominator for everything below | **Read this before acting on any rate.** |
| `on_time_delivery_rate`, `late_order_count`, `avg_delivery_delay_days` | Over **single-seller orders only** | Attributing a co-shipped order's lateness to every seller would blame each for the others. |
| `avg_review_score`, `negative_review_rate` | Same restricted scope | |
| `shipping_limit_breach_rate` | Share of item lines handed to the carrier late | The seller-attributable failure. |
| `gmv_share_of_platform` | Seller GMV / platform GMV | |
| `late_order_share_of_platform` | Seller late orders / platform late orders | |
| `late_contribution_excess` | `late_share − gmv_share` | **Positive = carries more lateness than trade.** A ranking aid, not a causal finding. |
| `gmv_at_risk` | GMV of late-or-negative single-seller orders | Exposure, not loss. |

## `marts.mart_category_performance`

Grain: **one row per English category name**. Publishes two delay rates because
they answer different questions:

* `late_item_share` — **item-weighted**: how much of this category's volume
  arrived late.
* `late_order_rate` — **order-weighted**, single-category orders only: how often
  an order of this category is late.

They can disagree. Both are shown so the disagreement is visible rather than
resolved by picking one.

## `marts.mart_geography_delivery`

Grain: **one row per `customer_state`**.

`promise_padding_days` = `avg_estimated_delivery_days − avg_actual_delivery_days`.
Published beside `on_time_delivery_rate` because a state can look punctual purely
through a longer promise. Ranking on on-time rate alone rewards padding.

## `marts.mart_delivery_review_relationship`

Grain: **one row per `delivery_delay_bucket`**. A descriptive contingency table.
`bucket_order` exists so charts sort correctly. **Association only** — see
ADR-0006.

## `marts.mart_seller_category_watchlist`

Grain: **one row per `(seller_id, category)`**.

| Field | Definition |
| --- | --- |
| `investigation_priority` | GMV share × observed problem rate × 1000 |
| `support_flag` | `sufficient` (≥ 10 orders and ≥ 10 delivered items) or `thin` |

`investigation_priority` is a **hand-specified ranking heuristic**, not a learned
or statistically validated score. It exists so that a 100%-late-over-two-orders
segment does not outrank a 20%-late-over-900-orders one. Anything marked `thin`
is anecdote.

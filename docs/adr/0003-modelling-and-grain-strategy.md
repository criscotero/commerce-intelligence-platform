# ADR-0003: Dimensional modelling and grain strategy

* **Status:** Accepted
* **Date:** 2026-08-11

## Context

Olist has three one-to-many relationships hanging off an order, and two of them
carry money:

```
order ──< order_items   (price, freight_value)
order ──< payments      (payment_value)
order ──< reviews       (review_score, free text)
```

Join any two of them and you get a cartesian product *inside each order*. In the
fixture dataset, `ORD_0001` has 3 item lines and 2 payment rows; the naive join
returns 6 rows, doubling GMV to R$ 700.00 and tripling payment value to
R$ 1,155.00. Nothing about the query looks wrong. It runs, it returns rows, and
it returns a *bigger* number — which is why this defect reaches production.

**Measured on the full export (2026-08-11):** 9,803 orders have multiple items
and 2,961 have multiple payments. The naive join inflates GMV by **+4.54%**
(R$ 13.59M → R$ 14.21M) and payment value by **+26.86%** (R$ 16.01M → R$ 20.31M).

There is a fourth, less obvious hazard: `geolocation` has many coordinate rows
per zip prefix — **1,000,163 rows across 19,015 prefixes, up to 1,146 rows for a
single prefix, mean 52.6**. Joining it raw to customers multiplies every order in
dense urban prefixes.

## Decision

### 1. Every fact stays at its source grain, and says so

| Model | Grain | Additive measures |
| --- | --- | --- |
| `fact_orders` | one row per `order_id` | delivery durations only — **no money** |
| `fact_order_items` | one row per `(order_id, order_item_id)` | `item_price`, `freight_value` |
| `fact_payments` | one row per `(order_id, payment_sequential)` | `payment_value` |
| `fact_reviews` | one row per `(review_id, order_id)` | `review_score` |

`fact_orders` deliberately carries **no monetary column**. It is the one table
everyone reaches for when they want "orders and revenue", so making that
impossible at the schema level removes the most common route into the defect.

### 2. Fan-out is collapsed before any join, never after

`mart_order_experience` is the pattern. Each one-to-many relation is aggregated
to exactly one row per order in an isolated CTE, and only then LEFT JOINed onto
the order spine. Three one-to-one joins cannot fan out. The model asserts
`unique: order_id`, and a regression test asserts its row count equals
`fact_orders`.

### 3. Natural keys, not surrogate keys

Olist ships 32-character hash identifiers that are already stable, unique and
non-reusable. Adding integer surrogates would buy nothing here — there is no
slowly-changing dimension, no late-arriving data and no cross-source key
conflict — while adding a lookup step to every join and a class of key-mapping
bugs. If SCD Type 2 history is ever needed, surrogates come with it.

### 4. `customer_id` is not a person

Olist issues a new `customer_id` per order; `customer_unique_id` is the stable
person. `dim_customer` is grained on `customer_id` because that is what orders
join to, and carries `customer_unique_id` as an attribute. **Measured
2026-08-11: 99,441 `customer_id` values against 96,096 people — counting the
former overstates the customer base by 3.48%.** All person-level metrics use
`customer_unique_id`.

### 5. `geolocation` is collapsed at the staging boundary

`stg_geolocation` reduces to one row per zip prefix — mean coordinate over
in-bounds points, modal city with alphabetical tie-breaking for determinism.
Nothing downstream may reference the raw table.

### 6. Where the star schema is bent, deliberately

* `dim_customer` and `dim_seller` denormalise geography from `dim_geography`
  rather than forcing consumers through a second join for `state`.
* `fact_order_items` denormalises order-level attributes (status, delay,
  customer state). Safe because that join is many-to-one, and it removes the
  need for most consumers to join `fact_orders` at all — which removes the
  temptation to join it to payments as well.
* `dim_date` exists and is conformed, but the facts also carry raw dates.
  Requiring a `dim_date` join for a simple date filter would be ceremony.

### 7. Order-level outcomes are not attributed to sellers or categories naively

An order can contain several sellers. Attributing its late delivery to all of
them blames each seller for the others' failures. `mart_seller_scorecard`
therefore reports commercial measures over all item lines but delivery and
review measures over **single-seller orders only**, and publishes
`single_seller_order_count` so the reader can judge the support.
`mart_category_performance` does the same with single-category orders, and
publishes both an item-weighted and an order-weighted delay rate because they
answer different questions and can disagree.

## Consequences

* No single table answers "orders, revenue and satisfaction" — you go through
  `mart_order_experience`. That is intentional friction in the right place.
* Seller and category outcome metrics have smaller denominators than their
  commercial metrics. Honest, and the support is published alongside.
* The rules are enforced by tests, not by convention:
  `tests/unit/test_fan_out.py` demonstrates each defect on fixture data with its
  exact inflated value, then asserts the shipped models produce the correct one.

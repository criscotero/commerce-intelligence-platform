# Source data dictionary

Prose rendering of `configs/sources.yml`, which is the machine-readable
authority. If the two disagree, the YAML is right and this file is stale.

**Dataset:** Olist Brazilian E-Commerce Public Dataset · Brazil · 2016-09 to
2018-10 · CC BY-NC-SA 4.0 · not committed to this repository.

Measured row counts (2026-08-11): customers 99,441 · geolocation 1,000,163 ·
orders 99,441 · order_items 112,650 · order_payments 103,886 · order_reviews
99,224 · products 32,951 · sellers 3,095 · category translation 70.
**Total 1,550,922 rows.**

This is one Brazilian marketplace operator. It is not a sample of Latin American
e-commerce, and results do not generalise beyond it.

Severity key: **F** = fatal (pipeline stops) · **W** = warning (recorded, continues).

---

## `customers` → `raw_customers`

One row per **customer record created for an order**. Primary key `customer_id`.

| Column | Type | Null | Notes |
| --- | --- | --- | --- |
| `customer_id` | string | no | **Order-scoped. Not a person.** A repeat buyer gets a new one per order. |
| `customer_unique_id` | string | no | The stable person key. Repeats across this table. |
| `customer_zip_code_prefix` | string | no | 5 digits, zero-padded. Numeric inference destroys the leading zero and breaks every geography join. |
| `customer_city` | string | no | Free text; spelling varies (`sao paulo` / `são paulo`). Lowercased in staging. |
| `customer_state` | string | no | 2-letter UF code. |

The `customer_id` / `customer_unique_id` distinction is the most consequential
subtlety in the source. `COUNT(customer_id)` overstates the customer base by
3.48% on the full export (99,441 ids vs 96,096 people, measured 2026-08-11).

---

## `geolocation` → `raw_geolocation`

One row per **captured coordinate**. **No primary key.** Highest fan-out risk in
the dataset.

| Column | Type | Null | Notes |
| --- | --- | --- | --- |
| `geolocation_zip_code_prefix` | string | no | Repeats — 19,015 distinct prefixes over 1,000,163 rows; up to **1,146 rows for one prefix**, mean 52.6. |
| `geolocation_lat` | float | no | Brazil bounding box −35.0 … 6.0. 29 rows out of range at source (0.003%). **W** |
| `geolocation_lng` | float | no | Brazil bounding box −75.0 … −32.0. 26 rows out of range (0.003%). **W** |
| `geolocation_city` | string | no | |
| `geolocation_state` | string | no | |

Collapsed to one row per prefix in `stg_geolocation` before anything joins to it.
Out-of-bounds coordinates are a warning, not fatal, because staging filters them —
making them fatal would render the real export unloadable.

---

## `orders` → `raw_orders`

One row per order. The warehouse spine. Primary key `order_id`.

| Column | Type | Null | Notes |
| --- | --- | --- | --- |
| `order_id` | string | no | |
| `customer_id` | string | no | → `customers.customer_id` **F** |
| `order_status` | string | no | `created`, `approved`, `invoiced`, `processing`, `shipped`, `delivered`, `unavailable`, `canceled` **F** |
| `order_purchase_timestamp` | timestamp | no | |
| `order_approved_at` | timestamp | yes | Payment approval. |
| `order_delivered_carrier_date` | timestamp | yes | Seller → carrier handover. Divides seller responsibility from carrier responsibility. |
| `order_delivered_customer_date` | timestamp | yes | Physical delivery. NULL for undelivered orders **and** for a handful marked delivered. |
| `order_estimated_delivery_date` | timestamp | no | The promise shown at checkout. Semantically a **date** — all delay arithmetic compares dates. |

| Rule | Severity | Why |
| --- | --- | --- |
| `delivery_not_before_purchase` | **F** | Physically impossible; indicates corruption. |
| `delivered_orders_have_delivery_date` | **W** | Occurs at source — **exactly 8 rows** (0.008%). Excluded from duration metrics, not imputed. |
| `approval_not_before_purchase` | **W** | Odd but survivable. |

---

## `order_items` → `raw_order_items`

One row per item line. Primary key `(order_id, order_item_id)`. **The only source
of monetary item values.** High fan-out risk.

| Column | Type | Null | Notes |
| --- | --- | --- | --- |
| `order_id` | string | no | → `orders.order_id` **F** |
| `order_item_id` | integer | no | **A 1..n sequence *within* the order**, not a global id. Joining on it alone cross-joins unrelated orders. |
| `product_id` | string | no | → `products.product_id` **F** |
| `seller_id` | string | no | → `sellers.seller_id` **F** |
| `shipping_limit_date` | timestamp | no | The seller's contractual handover deadline. |
| `price` | float | no | ≥ 0 **F**. Item value excluding freight. |
| `freight_value` | float | no | ≥ 0 **F**. Freight *charged to the customer*, not cost incurred. |

---

## `order_payments` → `raw_order_payments`

One row per payment transaction. Primary key `(order_id, payment_sequential)`.
High fan-out risk.

| Column | Type | Null | Notes |
| --- | --- | --- | --- |
| `order_id` | string | no | → `orders.order_id` **F** |
| `payment_sequential` | integer | no | ≥ 1. An order settled with voucher + card has two rows. |
| `payment_type` | string | no | `credit_card`, `boleto`, `voucher`, `debit_card`, `not_defined` **F**. Boleto is a Brazilian bank slip; there is no `pix` in this period. |
| `payment_installments` | integer | no | ≥ 0. Instalment purchasing is central to Brazilian retail. |
| `payment_value` | float | no | ≥ 0 **F**. Includes freight. |

`zero_value_payment` is a **W** — legitimate for fully voucher-covered lines.

**Never join this table directly to `order_items`.** An order with *i* items and
*p* payments yields *i × p* rows and multiplies both measures.

---

## `order_reviews` → `raw_order_reviews`

Satisfaction survey responses. Primary key `(review_id, order_id)`.

| Column | Type | Null | Notes |
| --- | --- | --- | --- |
| `review_id` | string | no | **Not unique on its own** — repeats across **814 rows**; 547 orders carry more than one review (max 3). |
| `order_id` | string | no | → `orders.order_id` **F** |
| `review_score` | integer | no | 1–5 **F** |
| `review_comment_title` | string | yes | Short, often carries the strongest polarity word. |
| `review_comment_message` | string | yes | Brazilian Portuguese free text. Absent on **58.73%** of reviews; **40,977 of 99,224** carry usable text. |
| `review_creation_date` | timestamp | no | When the survey was sent. |
| `review_answer_timestamp` | timestamp | no | When the customer replied. |

Response is voluntary, so scores are a self-selected sample — plausibly skewed
toward strong experiences in both directions.

---

## `products` → `raw_products`

One row per product. Primary key `product_id`.

| Column | Type | Null | Notes |
| --- | --- | --- | --- |
| `product_id` | string | no | |
| `product_category_name` | string | **yes** | Portuguese slug. NULL for 610 products → mapped to `sem_categoria`, never dropped. 13 slugs (0.039%) have no translation row. |
| `product_name_lenght` | integer | yes | **Misspelled at source.** Corrected to `product_name_length` in staging. |
| `product_description_lenght` | integer | yes | Also misspelled at source. |
| `product_photos_qty` | integer | yes | |
| `product_weight_g` | float | yes | Freight driver. |
| `product_length_cm` / `height_cm` / `width_cm` | float | yes | Combined into `product_volume_cm3` in `dim_product`. |

`unknown_category_mapping` is a **W**: some live slugs have no translation row.
They are kept with `is_translated = FALSE` rather than dropped, because dropping
them would silently understate those categories' GMV.

---

## `sellers` → `raw_sellers`

One row per seller. Primary key `seller_id`.

| Column | Type | Null | Notes |
| --- | --- | --- | --- |
| `seller_id` | string | no | |
| `seller_zip_code_prefix` | string | no | Zero-padded to 5. |
| `seller_city` | string | no | |
| `seller_state` | string | no | Heavily concentrated in SP. |

---

## `product_category_translation` → `raw_product_category_translation`

Portuguese → English category names. Primary key `product_category_name`.
**Deliberately incomplete** — see `dim_category`.

---

## Loading

Sources load in foreign-key order (`customers` → `orders` → `order_items`), and
`raw` tables are text-typed throughout: casting happens in staging, where a
failure surfaces against a named model instead of half-loading a table.

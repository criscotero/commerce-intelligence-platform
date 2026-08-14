# Test fixtures

Hand-authored miniature datasets. They exist so the whole platform - ingestion,
validation, the warehouse build, every model assertion and the NLP baseline -
runs end to end in CI in seconds, with no Kaggle download and no network.

They are the only CSVs tracked by Git; `.gitignore` blocks every other `*.csv`.

## `olist_mini/` - valid dataset

12 orders, 12 customers (10 distinct people), 5 sellers, 7 products, 18 item
lines, 15 payments, 13 reviews. Column names match the real Olist export
exactly, including the misspelled `product_name_lenght`.

It is small but not trivial - each row exists to exercise something:

| Feature exercised | Where |
| --- | --- |
| **Fan-out trap: 3 items x 2 payments** | `ORD_0001` - a naive join yields 6 rows and doubles GMV |
| **Fan-out trap: 3 items x 2 payments** | `ORD_0012` - second instance, larger values |
| **Geolocation fan-out** | `01310` has 4 coordinate rows; joining raw multiplies every São Paulo order |
| **Out-of-bounds coordinate** | `01310` row at `(0, 0)` must be filtered before the centroid is taken |
| **Repeat customer** | `PERSON_001` and `PERSON_002` each hold two `customer_id`s |
| **NULL product category** | `PROD_006` -> mapped to `sem_categoria`, never dropped |
| **Untranslated category** | `PROD_007` (`artigos_de_festas`) -> kept, `is_translated = FALSE` |
| **Every delay bucket** | early_8_plus, early_1_7, on_promise_day, late_1_3, late_4_7, late_8_15 |
| **Delivered with no timestamp** | `ORD_0010` - warning, excluded from duration metrics |
| **Canceled order with items and a review** | `ORD_0009` - must drop out of `is_valid_order` aggregates |
| **Undelivered order** | `ORD_0008` (shipped) - delay must be NULL, not 0 |
| **Two reviews on one order** | `ORD_0004` - proves the `(review_id, order_id)` grain |
| **Multi-seller order** | `ORD_0001` - excluded from per-seller delivery attribution |
| **Shipping-limit breach** | `ORD_0002` - carrier handover after the seller's deadline |
| **High freight ratio** | `ORD_0005` - R$25 freight on a R$40 item |

Known totals, asserted directly in `tests/unit/test_metrics.py`:

| Quantity | All orders | Valid orders only |
| --- | ---: | ---: |
| GMV | 2865.00 | 2765.00 |
| Freight | 367.00 | 357.00 |
| Payment value | 3232.00 | 3122.00 |
| Orders | 12 | 11 |
| Item lines | 18 | 17 |

## `olist_dirty/` - deliberately broken dataset

Every row violates something. Used only by the data quality tests, which assert
that each violation is detected and classified at the right severity: duplicate
primary key, missing key, orphan foreign key, negative price, negative payment,
unknown payment type, invalid order status, review score out of range, delivery
before purchase, approval before purchase, out-of-range coordinate, and a
category with no translation.

## `nlp/reviews_pt.csv` - Portuguese review corpus

72 short Brazilian Portuguese review texts, balanced across the three sentiment
classes, each tagged with the dissatisfaction theme it expresses. Large enough
for a stratified train/test split, small enough to train a TF-IDF baseline in
under a second. It is illustrative training data written for testing, not a
sample of real customer text: accuracy figures produced from it say the pipeline
works, and say nothing about how the model performs on the real corpus.

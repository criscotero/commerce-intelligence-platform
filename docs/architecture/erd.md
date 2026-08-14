# Entity relationships

## Source ERD (as Olist ships it)

```mermaid
erDiagram
    CUSTOMERS   ||--o{ ORDERS         : "places"
    ORDERS      ||--o{ ORDER_ITEMS    : "contains"
    ORDERS      ||--o{ ORDER_PAYMENTS : "settled by"
    ORDERS      ||--o{ ORDER_REVIEWS  : "reviewed by"
    PRODUCTS    ||--o{ ORDER_ITEMS    : "sold as"
    SELLERS     ||--o{ ORDER_ITEMS    : "fulfils"
    CATEGORY_TRANSLATION ||--o{ PRODUCTS : "names"
    GEOLOCATION }o--|| CUSTOMERS       : "locates (by zip prefix)"
    GEOLOCATION }o--|| SELLERS         : "locates (by zip prefix)"

    CUSTOMERS {
        string customer_id PK "order-scoped, NOT a person"
        string customer_unique_id "the actual person"
        string customer_zip_code_prefix
        string customer_city
        string customer_state
    }
    ORDERS {
        string order_id PK
        string customer_id FK
        string order_status
        timestamp order_purchase_timestamp
        timestamp order_approved_at
        timestamp order_delivered_carrier_date
        timestamp order_delivered_customer_date
        date order_estimated_delivery_date
    }
    ORDER_ITEMS {
        string order_id PK,FK
        int order_item_id PK "sequence WITHIN the order"
        string product_id FK
        string seller_id FK
        timestamp shipping_limit_date
        numeric price
        numeric freight_value
    }
    ORDER_PAYMENTS {
        string order_id PK,FK
        int payment_sequential PK
        string payment_type
        int payment_installments
        numeric payment_value
    }
    ORDER_REVIEWS {
        string review_id PK "NOT unique on its own"
        string order_id PK,FK
        int review_score
        string review_comment_title
        string review_comment_message "Brazilian Portuguese"
        timestamp review_creation_date
        timestamp review_answer_timestamp
    }
    PRODUCTS {
        string product_id PK
        string product_category_name "nullable"
        numeric product_weight_g
    }
    SELLERS {
        string seller_id PK
        string seller_zip_code_prefix
        string seller_state
    }
    GEOLOCATION {
        string geolocation_zip_code_prefix "NO primary key - many rows per prefix"
        numeric geolocation_lat
        numeric geolocation_lng
    }
```

### The three hazards visible in this diagram

1. **`ORDERS ||--o{ ORDER_ITEMS` and `ORDERS ||--o{ ORDER_PAYMENTS`** — two
   one-to-many relations off the same parent, both carrying money. Joining them
   to each other multiplies both. This is the defect
   `tests/unit/test_fan_out.py` exists for.
2. **`GEOLOCATION` has no primary key.** It is one row per captured coordinate.
   A raw join to customers multiplies every order in dense prefixes.
3. **`ORDER_REVIEWS.review_id` is not unique.** The working key is
   `(review_id, order_id)`.

## Warehouse ERD (what we build)

```mermaid
erDiagram
    DIM_CUSTOMER  ||--o{ FACT_ORDERS      : ""
    DIM_GEOGRAPHY ||--o{ DIM_CUSTOMER     : ""
    DIM_GEOGRAPHY ||--o{ DIM_SELLER       : ""
    DIM_CATEGORY  ||--o{ DIM_PRODUCT      : ""
    FACT_ORDERS   ||--o{ FACT_ORDER_ITEMS : ""
    FACT_ORDERS   ||--o{ FACT_PAYMENTS    : ""
    FACT_ORDERS   ||--o{ FACT_REVIEWS     : ""
    DIM_PRODUCT   ||--o{ FACT_ORDER_ITEMS : ""
    DIM_SELLER    ||--o{ FACT_ORDER_ITEMS : ""
    FACT_ORDERS   ||--|| MART_ORDER_EXPERIENCE : "1:1"

    FACT_ORDERS {
        string order_id PK "grain: one row per order"
        string customer_id FK
        boolean is_delivered
        boolean is_late
        boolean is_on_time
        int estimated_delivery_days
        int actual_delivery_days
        int delivery_delay_days "NULL when undelivered, never 0"
        string delivery_delay_bucket
        int seller_handover_days
        int carrier_transit_days
    }
    FACT_ORDER_ITEMS {
        string order_id PK,FK "grain: one row per (order_id, order_item_id)"
        int order_item_id PK
        string product_id FK
        string seller_id FK
        numeric item_price "additive HERE and only here"
        numeric freight_value "additive HERE and only here"
        boolean is_shipping_limit_breach
        boolean is_intrastate_shipment
    }
    FACT_PAYMENTS {
        string order_id PK,FK "grain: one row per (order_id, payment_sequential)"
        int payment_sequential PK
        string payment_type
        numeric payment_value "additive HERE and only here"
    }
    FACT_REVIEWS {
        string review_id PK "grain: one row per (review_id, order_id)"
        string order_id PK,FK
        int review_score
        string sentiment_label "star-rating assumption, not a prediction"
        string review_comment_message
        int delivery_delay_days "joined from the order - the central link"
    }
    MART_ORDER_EXPERIENCE {
        string order_id PK "grain: one row per order"
        numeric gross_merchandise_value "pre-aggregated from items"
        numeric payment_amount "pre-aggregated from payments"
        int review_count "pre-aggregated from reviews"
        int min_review_score
        boolean is_experience_at_risk
    }
```

`FACT_ORDERS` has no monetary column. That is not an omission — it is the
control described in ADR-0003 §1.

`MART_ORDER_EXPERIENCE` is 1:1 with `FACT_ORDERS`. Everything one-to-many is
collapsed inside it before any join, which is why the platform can safely put
GMV, payment value and review score in one row.

## Grain reference

| Table | Grain | Row count on fixtures |
| --- | --- | ---: |
| `fact_orders` | one row per `order_id` | 12 |
| `fact_order_items` | one row per `(order_id, order_item_id)` | 18 |
| `fact_payments` | one row per `(order_id, payment_sequential)` | 15 |
| `fact_reviews` | one row per `(review_id, order_id)` | 13 |
| `dim_customer` | one row per `customer_id` | 12 |
| `dim_seller` | one row per `seller_id` | 5 |
| `dim_product` | one row per `product_id` | 7 |
| `dim_category` | one row per `product_category_name` | 6 |
| `dim_geography` | one row per `zip_code_prefix` | 9 |
| `dim_date` | one row per calendar date | 400 |
| `mart_order_experience` | one row per `order_id` | 12 |
| `mart_seller_scorecard` | one row per `seller_id` | 5 |
| `mart_category_performance` | one row per `product_category_name_english` | 6 |
| `mart_geography_delivery` | one row per `customer_state` | 8 |
| `mart_delivery_review_relationship` | one row per `delivery_delay_bucket` | 7 |
| `mart_seller_category_watchlist` | one row per `(seller_id, category)` | 10 |

Identical on PostgreSQL and DuckDB — asserted by the parity suite.

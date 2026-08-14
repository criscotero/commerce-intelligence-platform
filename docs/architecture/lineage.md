# Data lineage

Generated from the `@depends_on` declarations in the SQL model headers. Regenerate
the live view with:

```bash
uv run commerce analytics models
```

## Build order

25 models, materialised in dependency order. Assertion counts are per model.

| # | Model | Grain | Depends on | Assertions |
| ---: | --- | --- | --- | ---: |
| 1 | `staging.stg_customers` | one row per customer_id | `raw.raw_customers` | 3 |
| 2 | `staging.stg_geolocation` | one row per zip_code_prefix | `raw.raw_geolocation` | 3 |
| 3 | `staging.stg_order_items` | one row per (order_id, order_item_id) | `raw.raw_order_items` | 4 |
| 4 | `staging.stg_order_payments` | one row per (order_id, payment_sequential) | `raw.raw_order_payments` | 5 |
| 5 | `staging.stg_order_reviews` | one row per (review_id, order_id) | `raw.raw_order_reviews` | 4 |
| 6 | `staging.stg_orders` | one row per order_id | `raw.raw_orders` | 4 |
| 7 | `staging.stg_product_category_translation` | one row per product_category_name | `raw.raw_product_category_translation` | 2 |
| 8 | `staging.stg_products` | one row per product_id | `raw.raw_products` | 3 |
| 9 | `staging.stg_sellers` | one row per seller_id | `raw.raw_sellers` | 3 |
| 10 | `warehouse.dim_category` | one row per product_category_name | `stg_products`, `stg_product_category_translation` | 2 |
| 11 | `warehouse.dim_geography` | one row per zip_code_prefix | `stg_customers`, `stg_sellers`, `stg_geolocation` | 3 |
| 12 | `warehouse.dim_customer` | one row per customer_id | `stg_customers`, `dim_geography` | 3 |
| 13 | `warehouse.dim_date` | one row per calendar date | `stg_orders` | 4 |
| 14 | `warehouse.dim_product` | one row per product_id | `stg_products`, `dim_category` | 3 |
| 15 | `warehouse.dim_seller` | one row per seller_id | `stg_sellers`, `dim_geography` | 3 |
| 16 | `warehouse.fact_orders` | one row per order_id | `stg_orders`, `dim_customer` | 7 |
| 17 | `warehouse.fact_order_items` | one row per (order_id, order_item_id) | `stg_order_items`, `fact_orders`, `dim_product`, `dim_seller` | 7 |
| 18 | `warehouse.fact_payments` | one row per (order_id, payment_sequential) | `stg_order_payments`, `fact_orders` | 5 |
| 19 | `warehouse.fact_reviews` | one row per (review_id, order_id) | `stg_order_reviews`, `fact_orders` | 6 |
| 20 | `marts.mart_order_experience` | one row per order_id | `fact_orders`, `fact_order_items`, `fact_payments`, `fact_reviews` | 6 |
| 21 | `marts.mart_category_performance` | one row per category (English) | `fact_order_items`, `mart_order_experience` | 5 |
| 22 | `marts.mart_delivery_review_relationship` | one row per delivery_delay_bucket | `mart_order_experience` | 3 |
| 23 | `marts.mart_geography_delivery` | one row per customer_state | `mart_order_experience` | 5 |
| 24 | `marts.mart_seller_category_watchlist` | one row per (seller_id, category) | `fact_order_items`, `mart_order_experience` | 5 |
| 25 | `marts.mart_seller_scorecard` | one row per seller_id | `fact_order_items`, `dim_seller`, `mart_order_experience` | 6 |

**Total: 104 assertions.**

## Lineage graph

```mermaid
graph LR
    subgraph raw
        R_CUS[raw_customers]
        R_GEO[raw_geolocation]
        R_ORD[raw_orders]
        R_ITM[raw_order_items]
        R_PAY[raw_order_payments]
        R_REV[raw_order_reviews]
        R_PRD[raw_products]
        R_SEL[raw_sellers]
        R_CAT[raw_product_category_translation]
    end

    subgraph staging
        S_CUS[stg_customers]
        S_GEO[stg_geolocation]
        S_ORD[stg_orders]
        S_ITM[stg_order_items]
        S_PAY[stg_order_payments]
        S_REV[stg_order_reviews]
        S_PRD[stg_products]
        S_SEL[stg_sellers]
        S_CAT[stg_product_category_translation]
    end

    subgraph warehouse
        D_GEO[dim_geography]
        D_CUS[dim_customer]
        D_SEL[dim_seller]
        D_CAT[dim_category]
        D_PRD[dim_product]
        D_DAT[dim_date]
        F_ORD[fact_orders]
        F_ITM[fact_order_items]
        F_PAY[fact_payments]
        F_REV[fact_reviews]
    end

    subgraph marts
        M_EXP[mart_order_experience]
        M_SEL[mart_seller_scorecard]
        M_CAT[mart_category_performance]
        M_GEO[mart_geography_delivery]
        M_DEL[mart_delivery_review_relationship]
        M_WAT[mart_seller_category_watchlist]
    end

    R_CUS --> S_CUS
    R_GEO --> S_GEO
    R_ORD --> S_ORD
    R_ITM --> S_ITM
    R_PAY --> S_PAY
    R_REV --> S_REV
    R_PRD --> S_PRD
    R_SEL --> S_SEL
    R_CAT --> S_CAT

    S_CUS --> D_GEO
    S_SEL --> D_GEO
    S_GEO --> D_GEO
    S_CUS --> D_CUS
    D_GEO --> D_CUS
    S_SEL --> D_SEL
    D_GEO --> D_SEL
    S_PRD --> D_CAT
    S_CAT --> D_CAT
    S_PRD --> D_PRD
    D_CAT --> D_PRD
    S_ORD --> D_DAT

    S_ORD --> F_ORD
    D_CUS --> F_ORD
    S_ITM --> F_ITM
    F_ORD --> F_ITM
    D_PRD --> F_ITM
    D_SEL --> F_ITM
    S_PAY --> F_PAY
    F_ORD --> F_PAY
    S_REV --> F_REV
    F_ORD --> F_REV

    F_ORD --> M_EXP
    F_ITM --> M_EXP
    F_PAY --> M_EXP
    F_REV --> M_EXP

    M_EXP --> M_SEL
    F_ITM --> M_SEL
    D_SEL --> M_SEL
    M_EXP --> M_CAT
    F_ITM --> M_CAT
    M_EXP --> M_GEO
    M_EXP --> M_DEL
    M_EXP --> M_WAT
    F_ITM --> M_WAT
```

## Reading the graph

`mart_order_experience` is the convergence point: it is the only model with all
four facts upstream, and everything downstream of it inherits its one-row-per-order
guarantee. That is why the fan-out control is concentrated there rather than
distributed across six marts.

`fact_order_items` also feeds three marts directly. Those are the cases where an
*item-weighted* measure is wanted (category GMV, seller GMV, item-level delay
share) and going through the order-grain mart would lose the item detail. Each
of those marts documents which weighting it uses.

## Metric lineage

| Metric | Resolves to |
| --- | --- |
| `gmv` | `fact_order_items.item_price` → `mart_order_experience.gross_merchandise_value` |
| `payment_value` | `fact_payments.payment_value` → `mart_order_experience.payment_amount` |
| `freight_value` | `fact_order_items.freight_value` → `mart_order_experience.freight_amount` |
| `delivery_delay_days` | `stg_orders` timestamps → `fact_orders.delivery_delay_days` |
| `on_time_delivery_rate` | `fact_orders.is_on_time` / `is_delivered` |
| `review_score` | `stg_order_reviews.review_score` → `fact_reviews` |
| `negative_review_rate` | `fact_reviews.is_negative_review` |
| `gmv_at_risk` | `mart_order_experience.is_experience_at_risk` × `gross_merchandise_value` |

Every one of these is defined once, in `configs/metrics.yml`.

/*
@model       dim_date
@layer       warehouse
@grain       one row per calendar date
@description Conformed date spine covering the observed order period. Built
             with a recursive CTE rather than a `generate_series` table
             function because the recursive form parses identically on
             PostgreSQL and DuckDB. The bounds are supplied by the build
             pipeline as `{{ date_start }}` / `{{ date_end }}` literals derived
             from staging.stg_orders, so the spine always covers the data
             actually loaded and never more.
@depends_on  staging.stg_orders
@test        unique: date_day
@test        not_null: date_day, year_month, calendar_year
@test        row_count: > 0
@test        expression: month_number BETWEEN 1 AND 12
*/
WITH RECURSIVE spine (date_day) AS (
    SELECT CAST({{ date_start }} AS DATE)
    UNION ALL
    SELECT CAST(date_day + INTERVAL '1 day' AS DATE)
    FROM spine
    WHERE date_day < CAST({{ date_end }} AS DATE)
)

SELECT
    date_day,
    CAST(EXTRACT(YEAR  FROM date_day) AS INTEGER)                               AS calendar_year,
    CAST(EXTRACT(MONTH FROM date_day) AS INTEGER)                               AS month_number,
    CAST(EXTRACT(DAY   FROM date_day) AS INTEGER)                               AS day_of_month,
    CAST(EXTRACT(QUARTER FROM date_day) AS INTEGER)                             AS calendar_quarter,
    CAST(EXTRACT(YEAR  FROM date_day) AS INTEGER) * 100
        + CAST(EXTRACT(MONTH FROM date_day) AS INTEGER)                         AS year_month,
    CAST(DATE_TRUNC('month', CAST(date_day AS TIMESTAMP)) AS DATE)              AS month_start_date,
    CAST(EXTRACT(DOW FROM date_day) AS INTEGER)                                 AS day_of_week,
    CASE WHEN CAST(EXTRACT(DOW FROM date_day) AS INTEGER) IN (0, 6)
         THEN TRUE ELSE FALSE END                                               AS is_weekend
FROM spine

-- Executed once, on first initialisation of the PostgreSQL data volume.
-- Layer boundaries are physical schemas so that lineage is visible in the
-- catalogue itself and grants can differ per layer.

CREATE SCHEMA IF NOT EXISTS raw;         -- 1:1 landing copies of the source CSVs
CREATE SCHEMA IF NOT EXISTS staging;     -- typed, deduplicated, renamed
CREATE SCHEMA IF NOT EXISTS warehouse;   -- conformed dimensions and facts
CREATE SCHEMA IF NOT EXISTS marts;       -- question-shaped analytical models
CREATE SCHEMA IF NOT EXISTS quality;     -- data quality and model assertion results

COMMENT ON SCHEMA raw IS 'Landing zone. One table per Olist CSV, text-typed, never edited in place.';
COMMENT ON SCHEMA staging IS 'Typed and cleaned source models. Grain equals the source grain.';
COMMENT ON SCHEMA warehouse IS 'Conformed dimensional layer. Every fact table documents its grain.';
COMMENT ON SCHEMA marts IS 'Business-question models built on top of the warehouse layer.';
COMMENT ON SCHEMA quality IS 'Results of data quality rules and warehouse assertions.';

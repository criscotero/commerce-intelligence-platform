# Roadmap

Prioritised by value per unit of effort. Everything in P0 is a prerequisite for
publishing any finding at all; nothing below P0 should start before P0 is done.

Status key: **○** not started · **◐** partially in place · **●** done.

---

## P0 — Make the platform produce real findings — **done 2026-08-11**

| # | Item | Status | Outcome |
| ---: | --- | :---: | --- |
| 1 | **Run the full Olist export end to end** | ● | 1,550,922 source rows loaded, 25 models built, **104/104 assertions passed** on PostgreSQL. No model or contract changes were needed to accommodate real data. |
| 2 | **Tune contract severities against reality** | ● | 7 findings, **0 fatal**. Every fatal-classified rule returned zero failing rows; every warning fired at ≤0.08% except "review has no comment" at 58.73%, which is the shape of the corpus. **No severity changed** — reasoning recorded per rule in `configs/sources.yml` under `observed` / `decision`. |
| 3 | **Populate README §Findings** | ● | 12 findings (F1–F12), each with its command, scope filter and claim type. No causal claims. |
| 4 | **Profile and index the PostgreSQL build** | ● | Load 40.5 s; build 50.6 s cold, 19.5–30.9 s warm; assertions 5.6 s. **No indexes added** — `EXPLAIN ANALYZE` shows seq scans feeding hash joins, and the SELECTs are already a minority of each model's time. A `work_mem` disk-spill was found, measured, and rejected: its effect is smaller than the 2.6× run-to-run variance. See [architecture/overview.md](architecture/overview.md#measured-performance-and-why-there-are-no-indexes). |
| 5 | **Retrain the NLP baseline on real Portuguese text** | ● | 40,977 commented reviews. Macro F1 0.655 (three-class), 0.879 (negative-vs-rest), 0.926 (drop-neutral) against majority baselines of 0.262/0.423/0.415. |

**What P0 changed about the design:** nothing structural. The grains, the
fatal/warning split and the fan-out controls all survived contact with 100k
orders unmodified. The one substantive surprise was that the export is *cleaner*
than the contracts assumed — which is itself worth knowing, because it means the
fatal rules are cheap insurance rather than routine friction.

## P1 — Analytical depth

| # | Item | Status | Notes |
| ---: | --- | :---: | --- |
| 6 | **Delay/satisfaction relationship with controls** | ○ | Currently a raw contingency table. A regression with state, category, price band and distance as controls upgrades the claim from *association* to *adjusted association* — still not causal, and it must stay labelled that way (ADR-0006). |
| 7 | **Seller cohort analysis** | ○ | Does fulfilment quality degrade as a seller scales? A natural question the current per-seller snapshot cannot answer. |
| 8 | **Repeat-purchase behaviour** | ○ | `customer_unique_id` is already carried. Does a late first order reduce the probability of a second? Observational, heavily confounded, worth measuring carefully. |
| 9 | **Seller-to-customer distance** | ○ | `dim_geography` already holds coordinates. Haversine distance is likely the strongest available predictor of delivery duration and is currently unused. |
| 10 | **Promise-padding analysis** | ◐ | `promise_padding_days` exists per state. Extend to seller and category: which segments are meeting their promise by padding it rather than by shipping faster? |
| 11 | **Time-series decomposition** | ○ | `dim_date` is built but barely used. Seasonality, the November 2017 spike, and whether delay rates worsen under load. |

## P2 — NLP maturity

| # | Item | Status | Notes |
| ---: | --- | :---: | --- |
| 12 | **Transformer benchmark (BERTimbau)** | ○ | Optional extra already declared. **Bar: +5 macro F1 points on the held-out split**, published beside the baseline with both confusion matrices, or it does not replace the baseline (ADR-0005). |
| 13 | **Human-labelled theme sample** | ○ | Label ~500 reviews for dissatisfaction theme. Without it, the tagger's accuracy is unknown — the current agreement figure is against a hand-written fixture, which is not a validation set. |
| 14 | **Supervised theme classifier** | ○ | Depends on 13. The lexicon becomes the weak-supervision seed it was designed to be. Only worth doing once there is ground truth to beat. |
| 15 | **Aspect-level extraction** | ○ | "Product good, delivery terrible" currently resolves to `ambiguous`. Aspect-based sentiment would score each aspect separately. |
| 16 | **Calibration** | ○ | If predicted probabilities are used for triage thresholds, they need to be calibrated. Reliability curves before anyone sets a cutoff. |

## P3 — Platform

| # | Item | Status | Notes |
| ---: | --- | :---: | --- |
| 17 | **Visualisations** | ○ | Few and strong, not a dashboard of vanity metrics: (a) delay-bucket × review-score heatmap, (b) state delivery choropleth, (c) seller GMV-share vs late-share scatter with the diagonal drawn, (d) NLP confusion matrix. |
| 18 | **Incremental builds** | ○ | Only if a full rebuild becomes slow enough to hurt. It is not today. |
| 19 | **Orchestration** | ○ | The CLI is currently sufficient. Prefect or Dagster once there is a schedule to keep. |
| 20 | **Migrate to dbt** | ○ | Deliberately deferred; ADR-0007 lists the five triggers that would change the call. |
| 21 | **API authentication** | ○ | Read-only and unauthenticated today. Required before anything is exposed beyond localhost. |
| 22 | **Great Expectations / Soda** | ○ | The bespoke quality engine covers the declared contracts. Revisit if the rule vocabulary outgrows it. |

---

## Explicitly out of scope

Recorded so they are visibly decisions rather than oversights.

* **Causal inference on delay → satisfaction.** No experiment, no random
  assignment, no instrument. The honest ceiling on this dataset is adjusted
  association (item 6). Anything stronger would be fabrication.
* **Revenue or profitability modelling.** Requires commission rates, tax and
  cost data that Olist does not publish (ADR-0004).
* **Generalising beyond Brazil.** One Brazilian marketplace operator, 2016–2018.
  Not a sample of Latin American e-commerce.
* **Real-time serving.** A historical public dataset with no live feed.
* **Customer PII work.** Identifiers are already anonymised hashes; nothing here
  attempts re-identification.

---

## Known risks

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Real data breaks the contracts | P0 blocked until severities are tuned | Expected; item 2 exists for it. Warnings are recorded with row counts rather than swallowed. |
| Fixture metrics get quoted as findings | Misleading portfolio claim | README states it explicitly; the report labels its source; nothing is committed to §Findings. |
| Portable-SQL constraint blocks a needed construct | Model rewrite or an engine-specific branch | ADR-0002 confines dialect handling to three methods; parity suite catches divergence. |
| Review self-selection | Satisfaction metrics are biased | Documented in the metric contract. Response rate is published per delay bucket so the bias is at least visible. |
| Single-seller-order attribution shrinks denominators | Thin support for co-shipping sellers | `single_seller_order_count` and `support_flag` are published alongside every rate. |

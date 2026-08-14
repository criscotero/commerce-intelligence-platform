# ADR-0006: Integrating customer sentiment with operational data

* **Status:** Accepted
* **Date:** 2026-08-11

## Context

This is the project's central thesis:

```
orders + sellers + products + payments + delivery performance + reviews
                              ↓
                   operational intelligence
```

Sentiment classification on its own is a solved, low-value exercise. The value
is in the join: putting a delay measured in days next to a score given by the
customer who waited those days, and then separating *what kind* of dissatisfaction
each review expresses — a carrier problem, a broken product, or a seller who
never replied — because those three findings go to three different teams.

The hard part is doing this without manufacturing causal claims. The dataset is
observational: no experiment, no random assignment, no instrument. Late orders
differ from punctual ones in distance, category, seller, season and customer
expectation, all unobserved or partially observed.

## Decision

### 1. The join happens in the warehouse, not in a notebook

`fact_reviews` carries the delivery outcome of the order it refers to —
`delivery_delay_days`, `delivery_delay_bucket`, `is_late`, `actual_delivery_days`
— so review text arrives at the NLP layer already accompanied by the operational
facts. `load_reviews_from_warehouse` returns text *and* context in one frame.

`mart_delivery_review_relationship` publishes the contingency table between
delay bucket and score distribution.

### 2. Claim types are labelled, in the artefacts themselves

Four categories, distinguished everywhere a number is published:

| Type | Example in this platform |
| --- | --- |
| **Descriptive** | "Orders in bucket `late_8_15` average 1.4 stars." |
| **Correlation** | "Average review score declines monotonically across delay buckets." |
| **Prediction** | "The classifier assigns `negative` with macro F1 0.62 on held-out data." |
| **Causal** | Not supported. Nothing in this dataset establishes it. |

`sql/analytics/q_delay_vs_review_score.sql` carries this contract in its header;
the rendered report carries it as a table the reader passes before any figure;
the API attaches it to every query response. A table copied out of the report
takes its caveat with it.

Column names avoid causal verbs: `late_contribution_excess`, not "lateness
caused"; `gmv_at_risk`, not "revenue lost"; `investigation_priority`, not "root
cause".

### 3. Dissatisfaction themes are predicted signals from a documented heuristic

`nlp/experience_signals.py` tags reviews as `logistics`, `product_quality`,
`seller_service`, `ambiguous` or `none`, combining a Portuguese lexicon with the
operational facts already known about the order.

**Why a lexicon and not a supervised model.** There are no ground-truth theme
labels in the dataset. A supervised model would need labels that do not exist.
The lexicon is inspectable, cheap to correct, and is the weak-supervision source
a later supervised model can be trained against once its output has been
spot-checked by a human. That progression is on the roadmap; claiming a learned
model today would be a fabrication.

Four rules keep it honest:

* **Themes are gated on a dissatisfaction context.** "Entrega super rapida,
  chegou antes do prazo" contains three logistics terms and is *praise*. A
  tagger that files it under logistics dissatisfaction manufactures a delivery
  problem out of a compliment. This gate is tested directly.
* **Negation is respected.** "Sem problemas" contains the complaint stem
  `problema` and means the opposite. Cue stems are matched against the
  negation-marked token stream, not the raw text.
* **No decisive leader means `ambiguous`.** "Produto quebrado e a entrega
  atrasou" names two genuinely different failures; counting terms does not
  resolve which drove the rating. This is the "ambiguous/mixed reasons" bucket,
  and it is reported rather than resolved away.
* **Text and operations must agree for high confidence.** Confidence is
  `corroborated` only when the customer says "late" *and* the delivery record
  agrees. A delay complaint on a punctual order is kept but downgraded to
  `weak`, with the contradiction recorded in `operational_evidence` — because it
  is a real signal about expectation, just not about the carrier.

Every output column is prefixed `predicted_`.

### 4. Segment prioritisation is exposure-weighted, and its support is published

`mart_seller_category_watchlist` ranks by `investigation_priority` =
GMV share × observed problem rate. A 100% late rate over two orders is noise; a
20% rate over 900 orders is a programme of work. `support_flag` marks segments
below a minimum volume as `thin`.

This is a hand-specified ranking heuristic, stated as such. It is not learned
and not statistically validated.

## Consequences

* Findings read as "associated with" rather than "caused by". Less punchy, and
  defensible.
* The theme tagger has known limitations — a lexicon cannot handle sarcasm,
  and Portuguese morphology means stem selection matters. Overlapping stems were
  already found to distort theme voting and were fixed by de-duplicating the
  lexicon; a test guards the outcome.
* Establishing causality would need a design this data cannot support. The
  nearest honest step is a matched-comparison or a regression with controls,
  clearly labelled as adjusted association. That is on the roadmap, not claimed.

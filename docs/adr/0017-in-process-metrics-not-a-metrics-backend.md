# ADR-0017: In-process metrics, not a metrics backend

* **Status:** Accepted
* **Date:** 2026-08-14

## Context

The AI layer needs to answer, in production: is this getting slower, more
expensive, or more error-prone? The reflexive answer is a Prometheus client, an
exporter and a scrape target — or OpenTelemetry and a collector.

## Decision

**A thread-safe in-process registry — counters, sums and bounded latency
reservoirs — exposed as JSON at `GET /ai/metrics`.** No client library, no
exporter, no backend.

What is recorded matters more than what records it:

```
llm_requests_total          by task, model, outcome, stubbed
llm_tokens_total            input / output / cache_read, by model
llm_cost_usd_total          estimated, by model
llm_latency_ms              P50 / P95 / P99, by task
llm_retries_total           schema-validation retries, by task
guardrail_rejections_total  by violation kind
retrieval_latency_ms        P50 / P95 / P99
workflow_runs_total         by workflow and outcome
workflow_degraded_total     separately from outcome
```

Three of those are deliberate:

* **Failed calls are counted with their cost.** A validation failure still
  burned tokens; a dashboard that omits them understates spend.
* **`cache_read` is tracked separately.** A silent prompt-cache invalidation is
  invisible in latency and obvious in this number.
* **`degraded` is separate from `outcome`.** A degraded success is still a
  success to the caller and still an incident to an operator. Collapsing them
  hides the signal that says the provider is having a bad afternoon.

Structured JSON logging carries the same fields plus a request id bound in a
`ContextVar` at the edge, so one user question is reconstructable across
retrieval, both model calls and the guardrail decision.

## Alternatives considered

**`prometheus_client`.** Rejected at this scale. It adds a dependency and a
scrape contract to a service that has no scrape target configured; the
label-cardinality and registry-lifecycle concerns it brings are real work. The
seam to adopt it later is one function, `get_metrics()`.

**OpenTelemetry + a collector.** Rejected as infrastructure the workload does
not justify (§37 of the brief this repository was built against: no Kubernetes
for a demo, no Kafka without event streaming).

**A hosted LLM-observability product.** Rejected for a portfolio repository: it
would send prompts and user content to a third party, and it would replace the
demonstrable engineering with a vendor integration.

## Consequences

**Positive.** Zero added infrastructure; the metric surface is inspectable with
`curl`; the whole thing is ~120 lines and unit-tested; `MetricRegistry.reset()`
makes metric assertions possible in tests.

**Negative, and clearly so.** Metrics are per-process and reset on restart, so
they do not survive a deploy and do not aggregate across replicas. This is
adequate for a single-instance service and inadequate for a real fleet — at
which point the honest move is to swap the registry for a real client behind
`get_metrics()`, not to pretend this was ever a monitoring system.

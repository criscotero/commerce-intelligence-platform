# ADR-0016: Evaluation splits deterministic checks from generative ones

* **Status:** Accepted
* **Date:** 2026-08-14

## Context

An LLM system needs evaluation to be credible, and evaluation that needs a paid
API key on every push is evaluation that gets disabled. The usual resolutions
are both bad: run everything live and watch CI become slow, flaky and expensive;
or stub the model and report the resulting numbers as if they meant something.

The second is worse. A stubbed generation score looks like a result and is not.

## Decision

**Split the suites by whether the thing being measured is deterministic, and
gate CI only on the half that is.**

| Suite | Needs a key | Gates CI | Measures |
| --- | --- | --- | --- |
| `retrieval` | no | yes | Recall@k, MRR, nDCG@k, refusal rate |
| `sql_policy` | no | yes | adversarial block rate, false-rejection rate |
| `triage` (routing) | no | yes | routing precision/recall/F1, escalation rate |
| `ask` | **yes** | no | answer correctness, refusal correctness, cost, latency |
| `triage_extraction` | **yes** | no | aspect F1, span groundedness |

The split is not a cost compromise. It reflects where the risk is: a retrieval
or guardrail regression is a correctness or security failure that must never
merge, while a small drift in prose quality is something to notice and
investigate.

Three consequences of that design:

* **The deterministic suites are also pytest tests** (`tests/eval/`), with
  explicit numeric floors. A recall drop fails the build like a failing unit
  test.
* **Live suites skip rather than stub.** Without credentials, `run_evals.py`
  reports them as skipped with the reason, and never emits a number.
* **Every report carries provenance** — prompt versions, model ids, and a
  `stubbed` flag — so a number can never be quoted without the configuration
  that produced it.

## Current measured results

`uv run python scripts/run_evals.py` (offline, reproducible):

```
retrieval    17/17   Recall@5 1.000   MRR 0.666   nDCG@5 0.748   refusal 1.000
sql_policy   27/27   adversarial block 16/16 (1.000)   false rejection 0.000
triage       18/18   routing F1 1.000   cost regressions 0   capability regressions 0
```

## Consequences

**Positive.** CI is free, fast and deterministic while still gating the
properties that matter most. Anyone can clone the repository and reproduce every
published number with no credentials.

**Negative — and this is the honest limitation.** Answer quality is **not**
regression-tested in CI. A prompt change that degrades generated SQL would pass
every automated gate here. The generation suites exist and are runnable, but
running them is a deliberate act requiring a key and a small spend, so in
practice they run less often than they should. Nothing in this repository claims
a measured answer-quality figure, because none has been measured.

**Also negative.** The labelled sets are small — 16 retrieval questions, 18
triage cases, 27 policy cases. They are curated rather than sampled, so they
measure the failure modes someone thought of. Case quality matters more than
count at this size, but the numbers should be read as "no known regression",
not as a population estimate.

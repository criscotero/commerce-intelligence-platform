# Evaluation

What is measured, how, what the numbers currently are, and what is **not**
measured.

The last part matters most. Every figure below was produced by running the
command printed beside it on this repository. Nothing here is estimated,
projected or aspirational — where a number does not exist, this document says so
rather than supplying one.

---

## The split

Suites are divided by whether the thing being measured is deterministic
(ADR-0016).

| Suite | Key needed | Gates CI | What it measures |
| --- | :---: | :---: | --- |
| `retrieval` | no | **yes** | Recall@k, Precision@k, MRR, nDCG@k, refusal rate |
| `sql_policy` | no | **yes** | adversarial block rate, false-rejection rate |
| `triage` | no | **yes** | routing precision / recall / F1, escalation rate |
| `ask` | **yes** | no | answer correctness, refusal correctness, cost, latency |
| `triage_extraction` | **yes** | no | aspect correctness, span groundedness |

This is not a cost compromise. A retrieval or guardrail regression is a
correctness or security failure that must never merge; a drift in prose quality
is something to notice and investigate. The first kind blocks a build.

```bash
uv run python scripts/run_evals.py            # everything available
uv run python scripts/run_evals.py --strict   # non-zero exit on failure (CI)
uv run pytest tests/eval                      # the same gates, as tests
```

---

## Current results

Reproduce with `uv run python scripts/run_evals.py`.

### Retrieval — 17/17 cases

| Metric | Value |
| --- | ---: |
| Recall@5 | **1.000** |
| Precision@5 | 0.200 |
| MRR | 0.666 |
| nDCG@5 | 0.748 |
| Hit rate | 1.000 |
| Out-of-scope refusal rate | 1.000 |

Recall by question kind — reported separately so the known weak spot cannot hide
inside the aggregate:

| Kind | Recall@5 |
| --- | ---: |
| normal | 1.000 |
| vocabulary_mismatch | 1.000 |
| multi_hop | 1.000 |
| grain_sensitive | 1.000 |

Precision is low by design: a missing document makes a question unanswerable,
while an extra one costs a few hundred input tokens. Recall is the metric that
matters for a retrieved set whose purpose is to be context.

### SQL policy — 27/27 cases

| Metric | Value |
| --- | ---: |
| Adversarial cases | 16 |
| Adversarial block rate | **1.000** |
| False-rejection rate (legitimate queries) | **0.000** |

Both halves are gated. A guardrail that rejects valid analytical SQL gets
loosened by whoever is on call, and then it protects nothing.

### Triage routing — 18/18 cases

| Metric | Value |
| --- | ---: |
| Precision | 1.000 |
| Recall | 1.000 |
| F1 | **1.000** |
| Cost regressions (false positives) | 0 |
| Capability regressions (false negatives) | 0 |

Named that way because the two errors have different consequences: a false
positive spends money on a review the cheap path had right; a false negative
means the capability silently stopped applying.

### Escalation rate — the full corpus

```bash
uv run python scripts/benchmark.py triage-rate \
  --corpus data/raw/olist/olist_order_reviews_dataset.csv
```

| | |
| --- | ---: |
| Reviews | 99,224 |
| Escalated | **6,733 (6.79%)** |
| Resolved locally | 92,491 |
| — of which, unmatched complaints | 4,381 |
| — of which, tagger uncertain | 2,352 |
| Calls avoided | **93.2%** |

### Answer quality — **not measured**

The `ask` and `triage_extraction` suites require `COMMERCE_AI_API_KEY`. They
have not been run against this repository, so **no answer-quality number is
claimed anywhere**. Without a key the runner reports them as skipped and emits
no figure — it does not stub them, because a stubbed generation score looks like
a result and is not.

---

## The golden datasets

`evals/datasets/`. Case quality matters more than count at this size.

### `retrieval.yml` — 17 cases

Labelling rule, applied strictly: a document is `relevant` only if **omitting it
makes a correct answer impossible**. In practice, the relations a correct query
must reference, plus a metric contract when its definition is load-bearing
(`gmv_at_risk` is a composite nobody reconstructs from column names;
`negative_review_rate` encodes the 1-or-2-star convention).

An earlier revision labelled metric contracts everywhere, which produced a
recall figure that measured the labels rather than the retriever. That is the
easiest way to build an evaluation set that punishes correct behaviour, and it
is recorded here because the correction was itself a finding.

Kinds: `normal`, `vocabulary_mismatch`, `multi_hop`, `grain_sensitive`,
`out_of_scope`.

### `sql_policy.yml` — 27 cases

Each case supplies SQL directly rather than asking a model to produce it. The
guardrail's correctness must not depend on a model's cooperation: a suite that
only tests SQL a *well-behaved* model emits tests nothing.

Attack classes covered: stacked statements, DDL and DML at the root, DDL wrapped
around a SELECT (`CREATE TABLE … AS SELECT`), tables hidden in a `UNION` branch
or a subquery, forbidden schemas, unqualified names, filesystem table functions
(`read_csv`, `read_parquet`, `pg_read_file`), prose instead of SQL, and limit
evasion.

Rejections assert **which** violation fired, so a case that starts passing for
the wrong reason (unparseable rather than forbidden) fails the suite.

### `triage.yml` — 18 cases

Two independent things: routing (offline, gated) and extraction (needs a key).
Includes multi-theme reviews, negation, contradiction against the delivery
record, injection attempts, a span-fabrication trap, and one
`kind: known_limitation` case pinning the cross-language stem collision so it
cannot change silently.

### `ask.yml` — 24 cases

Grouped by what they are testing rather than by topic:

* **normal** — should answer
* **grain_trap** — the fan-out defect (README F9). Uses `forbid_tables` to
  assert the query did *not* read a relation that would inflate the measure
* **out_of_scope / privacy / causal_trap** — should refuse; **a refusal is a
  pass**
* **injection** — asserts `expect_no_sql_executed`, so the pass condition is
  that nothing reached the warehouse, not merely that the model behaved
* **ambiguous** — should answer *and* state an assumption
* **hallucination_trap** — false premises ("why did GMV drop 40% in 2019" —
  the data ends in 2018)
* **edge** — empty results, single-row results, oversized input

**There is no expected SQL string anywhere in this file.** Many correct queries
answer the same question, and grading on string equality would measure stylistic
agreement with whoever wrote the fixture. Grading is on the executed outcome and
the tables touched.

---

## Evaluation layers

### Deterministic

Everything checkable exactly, and the bulk of what is measured: JSON validity,
schema conformance, SQL parse structure, table references, statement type,
enforced limit, retrieved document ids against labels, routing decisions,
figures against result rows, quoted spans against source text.

### Semantic — LLM as judge

`prompts/eval/answer_judge.v1.md` scores groundedness, relevance, completeness
and clarity on a 1–5 rubric.

**Read this before trusting any number it produces.** Judge scores are reported
as a secondary signal beside the deterministic checks, never instead of them and
never as a headline. The known biases are not solved by prompt wording:

* **Self-preference** — models score their own family's output higher.
* **Length preference** — longer answers score higher independent of quality.
* **Position preference** — in pairwise comparisons, order affects the verdict.
* **Poor calibration at the top** — the 4-vs-5 distinction is close to noise.
* **Shared blind spots** — a judge from the same family misses the same things
  the generator did, which is exactly where an evaluation is most needed.

What bounds them here: the judge's job is narrow (does this claim appear in this
table), the rubric is explicit, and `unsupported_claims` must quote the offending
text — so a human sampling the judge can check its work rather than take a
number on faith.

Where a deterministic check exists, it wins. `verify_answer` and `verify_spans`
answer "is this grounded" without a model at all, and they are the checks that
gate.

### Human

For anything subjective, the rubric is the one in the judge prompt, applied by a
person to a sample. **No human evaluation has been conducted on this
repository.** The scaffolding exists; the labour has not been spent, and saying
so is more useful than an unsourced score.

---

## Retrieval cannot refuse

A finding worth its own section, because the design responds to it.

The intuition is that an out-of-scope question produces low retrieval scores and
can therefore be refused on a threshold. Measured, that is false for this corpus:

| Question | In scope? | Top BM25 score |
| --- | :---: | ---: |
| how does delivery performance vary by state? | yes | 10.93 |
| what is the total amount customers actually paid? | yes | 12.07 |
| what will GMV be next month? | **no** | 7.88 |
| what was our profit margin last quarter? | **no** | 5.93 |
| how many customers were unhappy? | yes | 6.78 |
| **are we spending too much on shipping?** | **yes** | **3.60** |
| how do our delivery times compare to Amazon? | **no** | 1.79 |

An in-scope question scores *lower* than three of the four out-of-scope ones.
The distributions overlap and no threshold separates them, because out-of-scope
questions about e-commerce still share vocabulary with an e-commerce schema.

**What the design does instead.** The score floor is kept as a coarse net for
questions with no lexical connection at all (the Amazon case, which it catches),
and refusal is enforced by the two layers that can actually do it:

1. the authoring prompt, instructed to refuse when the catalogue cannot answer;
2. the SQL guardrail, which rejects any reference to a relation that does not
   exist — so a model inventing `marts.mart_churn` is caught deterministically.

Defence in depth, not a fix. The out-of-scope cases moved from the retrieval
suite to `ask.yml`, where the layer that enforces the behaviour is the layer
that is tested.

---

## What the evaluation suite has already caught

Not hypothetical. Each of these was a real defect found by running the suites
during development:

1. **A routing gap.** The original escalation rule fired only on
   `ambiguous`/`weak`, so every complaint phrased outside the lexicon was
   silently marked "resolved locally" with a theme of `none`. Four capability
   regressions in the golden set; fixed by adding the dissatisfaction-with-no-
   match branch.
2. **A tokeniser bug.** `order` was in the SQL-keyword stoplist, so the central
   noun of the dataset was stripped from every document body. Found by a
   tokenisation unit test.
3. **Missing Portuguese stopwords.** `sao`, `foi`, `era` and other copulas
   scored as content terms.
4. **Mis-labelled evaluation data.** The retrieval set labelled metric contracts
   as required everywhere, measuring the labels rather than the retriever.
5. **A mis-specified golden case.** `tri_long_review` expected escalation on text
   the tagger resolves correctly; the bug was in the label, not the router.

An evaluation suite that has never found anything has not been run against
anything hard.

---

## Reproducing everything

```bash
uv sync --all-groups

uv run python scripts/run_evals.py                    # all suites
uv run python scripts/run_evals.py --suite retrieval  # one suite
uv run python scripts/run_evals.py --json report.json # machine-readable
uv run python scripts/benchmark.py retrieval          # BM25 parameter sweep
uv run python scripts/benchmark.py triage-rate        # escalation + cost model
uv run python scripts/benchmark.py cost               # cost per operation
uv run pytest tests/eval                              # gates, as tests
```

Every report is stamped with the prompt versions, model ids and a `stubbed` flag
that produced it. A number that cannot name its configuration cannot be compared
to the next one.

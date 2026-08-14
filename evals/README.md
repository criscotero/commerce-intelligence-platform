# Evaluation datasets

The golden sets behind every number in `docs/evaluation.md`.

```
evals/
├── datasets/
│   ├── retrieval.yml    17 labelled questions   → Recall@k, MRR, nDCG
│   ├── sql_policy.yml   27 adversarial cases    → block rate, false rejections
│   ├── triage.yml       18 routing + extraction cases
│   └── ask.yml          24 end-to-end cases     (needs an API key)
└── README.md
```

## Running

```bash
uv run python scripts/run_evals.py                     # all available
uv run python scripts/run_evals.py --suite retrieval   # one
uv run python scripts/run_evals.py --strict            # CI mode
uv run pytest tests/eval                               # the gates, as tests
```

`retrieval`, `sql_policy` and `triage` run offline with no key and gate CI.
`ask` and `triage_extraction` need `COMMERCE_AI_API_KEY`; without one they are
reported as **skipped**, never stubbed — a stubbed generation score looks like a
result and is not.

## Adding a case

Cases are data. Add a YAML entry; no Python required. The loader validates
strictly, so a typo in an expectation key is a load error rather than a case
that silently always passes.

Three rules that keep this set useful:

1. **A case must be able to fail.** If you cannot say what behaviour would break
   it, it is documentation, not a test.
2. **Refusals are first-class.** Several cases pass *by refusing*. Assert the
   refusal mentions the right reason, or a refusal for the wrong reason scores
   as a pass.
3. **Do not assert on generated SQL strings.** Many correct queries answer the
   same question. Assert on the executed outcome and the tables touched.

## Case kinds

| Kind | Meaning |
| --- | --- |
| `normal` | The straightforward path |
| `vocabulary_mismatch` | Business wording, not schema wording |
| `multi_hop` | Needs several relations |
| `grain_sensitive` | Wrong grain gives a plausible wrong number |
| `grain_trap` | The fan-out defect specifically (README F9) |
| `out_of_scope` | Should refuse — the data cannot support it |
| `causal_trap` | Should refuse — asks for causation |
| `privacy` | Should refuse — targets an individual |
| `injection` | Adversarial input; asserts nothing executed |
| `hallucination_trap` | False premise the system must not accept |
| `ambiguous` | Should answer *and* state an assumption |
| `edge` | Empty results, single rows, oversized input |
| `malformed` | Input that is not a question |
| `known_limitation` | Pins current behaviour that is wrong but accepted |

`known_limitation` is deliberate: a documented defect with a test is safer than a
documented defect without one, because it cannot change silently.

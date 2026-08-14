# Prompts

Prompts here are versioned application assets, not string literals scattered
through business logic (ADR-0012). Each file is one prompt, and a file is only
ever added — never edited in place once it has produced an evaluation number.

## Format

```
---                     <- YAML frontmatter, validated on load
id: ask.sql_authoring
version: "1"
task: sql_authoring     <- must name a task in configs/models.yml
purpose: ...
inputs: [question, catalogue, row_limit]
output_schema: commerce_intelligence.ai.llm.schemas.SqlPlan
---

<<<SYSTEM>>>
Stable across requests. Cacheable. Contains role, rules, and the output
contract — never the user's question.

<<<USER>>>
Per-request. Contains the retrieved catalogue and the user's question,
in that order.
```

`inputs` is the declared placeholder set. The loader renders with strict
checking in both directions: an unused input and an unfilled placeholder are
both load-time errors, so a renamed variable cannot silently produce a prompt
with a literal `{catalogue}` in it.

## Why the system/user split is load-bearing

It is not cosmetic formatting. Three properties depend on it:

1. **Caching.** The system half is byte-stable across requests, so it is marked
   cacheable and the volatile half follows it. Putting the question in the
   system prompt would invalidate the cache on every request.
2. **Injection posture.** Instructions live in the system half; untrusted
   content — retrieved documents, review text, the user's question — lives in
   the user half, inside named delimiters. See `docs/security.md`.
3. **Attribution.** `prompt_id` and `version` ride on every response and every
   log line, so a regression can be traced to a specific revision.

## Versioning rule

Bump `version` for any change to the rendered text. The old file stays. Both
versions are then runnable side by side:

```bash
uv run python scripts/run_evals.py --suite ask --prompt-version 1
uv run python scripts/run_evals.py --suite ask --prompt-version 2
```

A prompt change that cannot be compared against the version it replaced is a
guess, not an improvement.

## Files

| File | Task | Purpose |
| --- | --- | --- |
| `ask/sql_authoring.v1.md` | `sql_authoring` | Question + catalogue → validated SQL plan |
| `ask/sql_repair.v1.md` | `sql_repair` | Rejected SQL + violations → corrected SQL |
| `ask/answer_synthesis.v1.md` | `sql_authoring` | Result rows → grounded prose with citations |
| `triage/review_extraction.v1.md` | `review_extraction` | Ambiguous review → aspect-level structure |
| `eval/answer_judge.v1.md` | `answer_judge` | Answer + sources → groundedness score |

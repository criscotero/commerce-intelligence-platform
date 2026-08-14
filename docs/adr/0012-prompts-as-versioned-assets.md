# ADR-0012: Prompts are versioned application assets

* **Status:** Accepted
* **Date:** 2026-08-14

## Context

The default place for a prompt is an f-string next to the call site. That works
until the first time someone asks a question this repository is built to answer
for every other artefact it produces: *which version of this produced that
number, and what changed since?*

A prompt embedded in code has no version, cannot be diffed independently of the
logic around it, cannot be A/B compared, and — when it interpolates a user's
question into the same string as its own rules — has no structural boundary
between instruction and data.

## Decision

**Each prompt is a file under `prompts/`, with YAML frontmatter and two
explicitly delimited halves.**

```
---
id: ask.sql_authoring
version: "1"
task: sql_authoring          # must name a task in configs/models.yml
inputs: [catalogue, question, row_limit]
output_schema: commerce_intelligence.ai.llm.schemas.SqlPlan
---
<<<SYSTEM>>>   stable, cacheable, contains the rules
<<<USER>>>     per-request, contains retrieved context and the question
```

The loader validates strictly in both directions: a placeholder used but not
declared is a load error, and an input declared but never used is *also* a load
error — the second catches a call site passing data the prompt silently drops.
A placeholder in the system half is rejected outright, because that half must
be byte-stable to be cacheable.

`prompt_id` and `version` ride on every `LLMRequest`, every `LLMResponse`, every
log line and every evaluation report.

### The system/user split is not formatting

Three properties depend on it:

* **Caching.** The system half is byte-stable across requests, so it carries a
  `cache_control` breakpoint. Putting the question there would invalidate the
  cache on every request — invisibly, since nothing would fail.
* **Injection posture.** Instructions live in the system half; untrusted content
  (retrieved documents, the user's question, review text) lives in the user half
  inside named delimiters (`docs/security.md`).
* **Attribution.** A behaviour change traces to a specific revision.

### Versioning rule

Bump `version` for any change to rendered text; the old file stays. Both are
then runnable side by side:

```bash
uv run python scripts/run_evals.py --suite ask --prompt-version 1
uv run python scripts/run_evals.py --suite ask --prompt-version 2
```

A prompt change that cannot be compared against what it replaced is a guess.

## Alternatives considered

**Prompts in Python constants.** Rejected: no independent version, and the
system/user boundary becomes a convention rather than a structure.

**A hosted prompt-management service.** Rejected. It moves prompts out of code
review and out of the repository, so a prompt change stops being a pull request
— which is the opposite of the property being bought here.

**Jinja templates.** Rejected as more machinery than needed. These prompts need
substitution, not logic; `str.format` with strict validation is enough, and
logic in a prompt template is a strong smell that it belongs in code.

## Consequences

**Positive.** Prompts are diffable and reviewable, a malformed one fails CI
rather than a user request, comparison between versions is a flag, and no call
site can drift from its template without a load error.

**Negative.** Rendering costs a file read (cached after first load), and the
strictness means adding an input requires editing both the template and the call
site — deliberately, since that is exactly the pairing that otherwise drifts.

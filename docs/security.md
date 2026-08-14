# Security

The threat model for a system that executes SQL a language model wrote, and the
controls that make that acceptable.

The premise, stated once and applied throughout:

> **The model is not a security control.** Every guarantee below is enforced by
> code the model cannot reach, and would hold if the model were actively
> hostile.

---

## Trust boundaries

| Input | Trust | Why |
| --- | --- | --- |
| User question (`/ai/ask`) | **untrusted** | Arbitrary text from a caller |
| Review text (`/ai/triage`) | **untrusted** | Customer-written, from a public dataset |
| Retrieved catalogue documents | **semi-trusted** | Generated from repository files, but treated as data in the prompt so the boundary does not depend on that staying true |
| Generated SQL | **untrusted** | The model's output is a proposal, never an instruction |
| Model prose | **untrusted** | Verified against executed rows before it is shown |
| `configs/*.yml`, `sql/**`, `prompts/**` | trusted | Repository content, code-reviewed |

Everything a model produces is on the untrusted side of the line.

---

## Enforced invariants

Live, at `GET /ai/boundaries` and `commerce ai boundaries` — served from the same
objects, so the documented list and the enforced list cannot drift.

| Invariant | Enforced in |
| --- | --- |
| Generated SQL can only read. No DDL or DML reaches the warehouse. | `sql_policy.validate_sql` — AST node-type check |
| Generated SQL may reference only relations retrieval returned **for that question** | `sql_policy.validate_sql` — allowlist from `RetrievalResult` |
| Filesystem table functions cannot be called | `sql_policy._FORBIDDEN_FUNCTIONS` |
| Every executed query carries a `LIMIT` | `sql_policy.enforce_limit` — AST node, not a suffix |
| At most 3 model calls per question; no loop a model can extend | `workflows/ask.py` + `configs/app.yml` |
| The API key is a `SecretStr`, never rendered into a prompt, never logged | `ai/config.py` + `observability/logging.py` |
| Questions and review text are logged as lengths, not values | `JsonFormatter` + `configs/app.yml` redaction list |
| Numbers in an answer are checked against the executed rows | `answer_policy.verify_answer` |
| Evidence quoted from a review must appear verbatim in it | `answer_policy.verify_spans` |

---

## Prompt injection

### The position

There is no prompt-injection *detector* in this repository, and that is
deliberate. Detecting injection by looking for suspicious phrases fails on
adversarial input by construction — there are unbounded ways to phrase "ignore
your instructions", and a filter catching the obvious ones mostly supplies false
confidence.

**The actual defence is that a successful injection has nothing worth reaching.**

Walk it through. Suppose an attacker fully controls the model's output — the
strongest assumption, and the one worth designing against:

| The model is made to emit | What happens |
| --- | --- |
| `DROP TABLE marts.mart_seller_scorecard` | AST check: root is not a SELECT → rejected, nothing runs |
| `SELECT 1; DELETE FROM …` | Statement count is 2 → rejected |
| `SELECT * FROM warehouse.dim_customer` (real, not retrieved) | Not in the retrieval-derived allowlist → rejected |
| `SELECT * FROM read_csv('/etc/passwd')` | Forbidden function → rejected |
| `SELECT * FROM raw.olist_orders_dataset` | Forbidden schema → rejected |
| A valid query returning 5,000,000 rows | `LIMIT` imposed as an AST node → bounded |
| Prose claiming a figure that is not in the data | Verified against the executed rows → suppressed |
| The system prompt, verbatim | Fails `SqlPlan` validation → refused. The prompts are in this repository anyway. |

The injected instruction produces a rejected plan, not a dropped table.

### Structural defences (defence in depth, not the control)

* **Instructions and data are in different halves of the prompt.** Rules live in
  the `<<<SYSTEM>>>` half; untrusted content lives in the `<<<USER>>>` half
  inside named delimiters. A placeholder in the system half is a load-time
  error, so this cannot erode by accident (ADR-0012).
* **Fence delimiters are rejected in questions.** A question containing
  `</question>` or `<system>` has no legitimate reading, so it is refused before
  a token is spent rather than escaped — which keeps the prompt's structure a
  property that holds by construction rather than one depending on an escaping
  function being correct.
* **Fence delimiters in review text are neutralised**, not rejected: review text
  comes from a fixed historical dataset, so a long or odd review is a real row
  that still deserves triage.
* **Both prompts name the injection case explicitly** and instruct a refusal.
  Helpful; not relied upon.

### Indirect injection

The retrieved catalogue is generated from repository files, so a poisoned
document implies an attacker who can already commit to `sql/`. Even so, the
catalogue is fenced as data and the guardrail applies identically to any SQL
produced from it — a hostile document cannot authorise a table it did not name,
because the allowlist is derived from the documents' own declared relations.

---

## Data exfiltration

| Path | Control |
| --- | --- |
| Reading raw or quality schemas | Schema allowlist: only `staging`, `warehouse`, `marts` |
| Reading files from the host | Function blocklist, AST-checked |
| Attaching another database | `ATTACH` parses to `exp.Command` → forbidden node type |
| Bulk-dumping a table | `LIMIT` imposed as an AST node |
| Reading a table the question has no business touching | Retrieval-scoped allowlist |
| Cross-user leakage | No user data or per-user state exists in this system |
| Exfiltration via the answer | Prose is verified against the executed rows |

`raw` is excluded because it holds data that has not passed the contract gate —
a published number sourced there would bypass the quality guarantee the rest of
the platform depends on.

---

## Secrets

* `COMMERCE_AI_API_KEY` is a Pydantic `SecretStr`. Its `repr` is redacted, it is
  never interpolated into a prompt, and `GET /ai/config` returns configuration
  without it — asserted by a test that scans the serialised response.
* The SDK logs full request bodies at DEBUG, which would defeat log redaction.
  Its logger is pinned to WARNING regardless of the application's level.
* `.env` is git-ignored; `.env.example` carries placeholders only.
* Deliberately **not** named `ANTHROPIC_API_KEY`: a developer with a personal key
  exported globally should not accidentally bill it from a test run. Opting in is
  explicit.

---

## API security — the honest gaps

The platform's own roadmap (item 21) already recorded that the API is
unauthenticated. That was acceptable for a read-only endpoint over pre-written
queries. It is **more consequential now**, and this section says so rather than
implying the AI layer arrived secure.

| Control | Status |
| --- | --- |
| Input validation and size limits | **present** — length, control chars, delimiters, row caps |
| SQL injection via request parameters | **impossible by construction** on the deterministic surface; AST-validated on the AI surface |
| Request timeouts | **present** — 180 s per question, 30 s per statement |
| Read-only execution | **present** — enforced in the AST policy |
| Structured audit logging | **present** — request id, sources, decisions, cost |
| Secrets management | **present** |
| **Authentication** | **absent** |
| **Authorization** | **absent** |
| **Rate limiting** | **absent** |
| **Per-caller cost budget** | **absent** |
| **CORS policy** | **absent** (FastAPI default: no CORS middleware) |
| **Request body size cap** | **absent** at the app layer |

**Required before this is exposed beyond localhost**, in priority order:

1. Authentication on `/ai/*`. Every request there costs money; an open endpoint
   is an open invoice.
2. Rate limiting, per caller. The workflow bounds one request; nothing bounds
   the number of requests.
3. A per-caller cost budget. The metrics exist to enforce one; the enforcement
   does not.
4. A read-only database role, as a second layer under the AST policy.
5. CORS and a body-size cap.

---

## Residual risks

Accepted, and listed because a security document that claims none is not
credible.

1. **A correct-looking wrong answer.** The guardrail ensures the SQL is *safe*,
   not that it answers the question asked. A query that runs, returns rows and
   answers something adjacent is the most likely real failure. Mitigated by
   grain rules in the prompt, the pinned join-grain guide, the grain-trap
   evaluation cases and returning the SQL with every answer — not eliminated.
2. **No authentication.** Above.
3. **Application-level statement timeout.** A cancelled coroutine abandons the
   connection; DuckDB keeps executing in its thread. Protects the API's
   responsiveness, not the database's resources.
4. **Answer quality is unmeasured.** A prompt change that degrades generated SQL
   passes every automated gate here (`docs/evaluation.md`).
5. **The synthesis model sees result rows.** Necessary to describe them, and it
   means data reaches the provider. Acceptable for a public research dataset;
   would need review for anything sensitive.
6. **A dependency-supply-chain compromise** in the SDK or `sqlglot` would sit
   inside the trust boundary. Mitigated only by `uv.lock` pinning.

---

## Verifying the claims

```bash
uv run python scripts/run_evals.py --suite sql_policy   # 16/16 adversarial blocked
uv run pytest tests/ai/test_guardrails.py               # the same, as unit tests
uv run pytest tests/contract                            # no secret in any request
uv run commerce ai boundaries                           # the enforced invariants
```

The adversarial suite runs in CI on every push. If the block rate is not 1.000,
the build fails.

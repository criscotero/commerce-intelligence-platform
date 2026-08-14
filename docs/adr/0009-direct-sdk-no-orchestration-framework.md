# ADR-0009: Direct provider SDK, no orchestration framework

* **Status:** Accepted
* **Date:** 2026-08-14

## Context

The two AI features (ADR-0008) need: a model call, structured output, retries,
timeouts, a retrieval step and a two-branch control flow. Every one of those has
an off-the-shelf abstraction in LangChain or LlamaIndex, and reaching for one is
the default move.

## Decision

**Use the Anthropic SDK directly, behind a one-method internal Protocol.**

```python
class LLMClient(Protocol):
    async def generate(self, request: LLMRequest) -> LLMResponse: ...
```

Two implementations: `AnthropicClient` (live) and `StubClient` (offline).
`commerce_intelligence.ai.llm.client` is the only module in the repository that
imports `anthropic`.

## Alternatives considered

**LangChain / LlamaIndex.** Rejected. What they provide here is a chain
abstraction over a pipeline that is 40 lines of explicit `await` calls, a
retriever interface over an index we wrote because we needed field boosting the
generic one does not do (ADR-0011), and an output parser over a Pydantic model
we validate anyway. What they cost is a large dependency surface, an indirection
layer between a stack trace and the request that caused it, and version churn on
a repository whose other dependencies are stable. The trade is bad at this size.

**Provider-neutral abstraction over several SDKs.** Rejected as premature.
There is one provider. The Protocol above is a boundary, not a portability
layer: it exists so that token accounting, retry policy and output validation
live in one place, and so a second implementation is possible — which it already
is, and the second implementation is the stub.

**No abstraction at all — call the SDK from the workflows.** Rejected. That is
where the cost tracking, the schema-validation retry and the error mapping would
have to be duplicated per call site, and where the test suite would need a
network.

## Consequences

**Positive.**

* The whole model-calling path is one readable file. A reviewer can check that
  no forbidden parameter is sent, that the system prompt is cached, and that
  refusals are handled, by reading it.
* The stub transport falls out of the Protocol for free, which is what lets 339
  tests and three evaluation suites run with no API key (ADR-0016).
* Upgrading the SDK is a change in one module, and the contract tests pin the
  request shape so a silent breaking change fails CI.

**Negative.**

* Features the frameworks provide are ours to build if we ever want them:
  conversation memory, agent loops, tool routing. That is a real cost if the
  scope grows.
* We own the error-mapping code, which must track SDK changes.

**Trigger to revisit.** If this repository ever needs a genuine multi-step agent
with dynamic tool selection, the loop-and-state machinery becomes non-trivial
and a framework is worth re-evaluating. ADR-0015 records why it does not need
one today.

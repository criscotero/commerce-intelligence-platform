"""The AI layer: retrieval, model access, guardrails and the two workflows.

The rest of the platform is deterministic by construction - SQL models, metric
contracts, a quality engine. This package is where probabilistic behaviour is
allowed, and it is deliberately shaped so that the probabilistic part is small
and surrounded:

    commerce_intelligence.ai
    +-- config       policy loaded from configs/*.yml, never inline constants
    +-- llm          the provider boundary: one Protocol, one real client, one stub
    +-- prompts      versioned templates with declared inputs and outputs
    +-- retrieval    BM25 over a catalogue generated from sql/ and configs/
    +-- guardrails   SQL policy enforcement via AST inspection
    +-- workflows    fixed pipelines - `ask` and `triage` - with bounded steps
    +-- observability structured events, token and cost accounting
    +-- security     untrusted-input handling and log redaction
    +-- evaluation   retrieval metrics, deterministic checks, judge scaffolding

Nothing outside this package imports the Anthropic SDK, and nothing inside
`workflows` decides which model to call: that is `llm.routing` reading
`configs/models.yml`.
"""

from __future__ import annotations

__all__ = ["__doc__"]

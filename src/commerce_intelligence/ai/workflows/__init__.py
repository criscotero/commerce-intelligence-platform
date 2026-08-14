"""The two workflows. Both are fixed pipelines, neither is an agent.

    ask.py     question -> retrieve -> author -> validate -> execute -> answer
    triage.py  review   -> deterministic router -> (extract) -> verify spans

ADR-0015 records the reasoning, but the short form is worth stating here because
"why not an agent" is the first question a reviewer asks of an LLM repository:

The step sequence in both workflows is known before the request arrives. Nothing
about a question changes whether it needs retrieval, or whether its SQL needs
validating, or whether the result needs narrating. When the sequence is fixed,
an agent loop adds a model call whose only job is to re-derive a decision that
is already in the code - and it adds the failure mode where that call gets the
decision wrong, unboundedly, at cost.

Where genuine branching exists it is deterministic and it is in code: the repair
branch fires on a guardrail rejection, the fallback branch fires on a provider
failure, and the triage escalation branch fires on a confidence threshold. Each
is one `if` with a testable condition, which is both cheaper and more reliable
than asking a model to make the same call.

The honest counter-case: if the ask surface later needed to plan multi-step
analyses - query, inspect, decide what to ask next - that is genuine open-ended
tool use and the tradeoff would change. It does not need that today.
"""

from __future__ import annotations

from commerce_intelligence.ai.workflows.ask import AskResult, AskWorkflow
from commerce_intelligence.ai.workflows.triage import (
    TriageDecision,
    TriageResult,
    TriageWorkflow,
    should_escalate,
)

__all__ = [
    "AskResult",
    "AskWorkflow",
    "TriageDecision",
    "TriageResult",
    "TriageWorkflow",
    "should_escalate",
]

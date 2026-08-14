"""The provider boundary.

Application code depends on :class:`~commerce_intelligence.ai.llm.client.LLMClient`
- a Protocol with a single method - and on the transport-neutral request and
response models. It never imports ``anthropic``.

That boundary is not speculative multi-provider abstraction; there is exactly
one real provider and ADR-0009 says so. It exists because three things need to
sit in one place: the token and cost accounting that makes this system
measurable, the retry and timeout policy that makes it survivable, and the
output validation that stops unvalidated model text from reaching business
logic. A second consumer of that boundary already exists - the stub transport
that lets the entire test suite and the deterministic evaluators run with no
API key.
"""

from __future__ import annotations

from commerce_intelligence.ai.llm.client import LLMClient, build_client
from commerce_intelligence.ai.llm.models import (
    LLMRequest,
    LLMResponse,
    TokenUsage,
)

__all__ = [
    "LLMClient",
    "LLMRequest",
    "LLMResponse",
    "TokenUsage",
    "build_client",
]

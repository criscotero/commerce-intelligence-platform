"""Turning Pydantic models into schemas the structured-output API accepts.

The provider's JSON-schema support is a strict subset of JSON Schema. Pydantic
emits the full thing. Sending an unsupported keyword is a 400, and the failure
arrives as an opaque validation message at request time rather than at import
time - so this module normalises the schema up front and the contract tests pin
the result.

Two rules the API enforces that Pydantic does not:

    * every object must carry ``additionalProperties: false``
    * range and length constraints (``minimum``, ``maxLength``, ``minItems``,
      ``pattern``, ...) are not supported and must be removed

Removing a constraint here does **not** remove it from validation. The model is
asked for a shape, and the response is then validated against the *original*
Pydantic model, constraints included. So a ``confidence: float = Field(ge=0,
le=1)`` is still enforced - just by us, on the way in, rather than by the
provider on the way out. That is the safer ordering anyway: it means the
constraint holds even when the response comes from the stub transport or a
replayed cassette.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

# Keywords the structured-output API rejects. Stripped from the schema sent to
# the provider, still enforced locally by Pydantic on the response.
_UNSUPPORTED_KEYWORDS = frozenset(
    {
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "pattern",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minProperties",
        "maxProperties",
        "minContains",
        "maxContains",
        # Pydantic annotates these for documentation; they carry no meaning for
        # the provider and only enlarge the prompt.
        "examples",
        "default",
    }
)


def _normalise(node: Any) -> Any:
    """Recursively strip unsupported keywords and pin ``additionalProperties``."""
    if isinstance(node, list):
        return [_normalise(item) for item in node]
    if not isinstance(node, dict):
        return node

    cleaned: dict[str, Any] = {
        key: _normalise(value) for key, value in node.items() if key not in _UNSUPPORTED_KEYWORDS
    }

    # Any node that describes an object - whether it says so via `type` or only
    # via `properties` - must forbid extra keys. Without this the provider
    # rejects the schema outright.
    if cleaned.get("type") == "object" or "properties" in cleaned:
        cleaned["additionalProperties"] = False

    return cleaned


def to_provider_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Render ``model`` as a provider-acceptable JSON schema.

    ``ref_template`` is left at Pydantic's default: ``$ref``/``$defs`` are
    explicitly supported, so nested models do not need to be inlined.
    """
    schema = model.model_json_schema()
    normalised = _normalise(schema)
    if not isinstance(normalised, dict):  # pragma: no cover - defensive
        raise TypeError(f"Schema for {model.__name__} did not normalise to an object")
    return normalised


def output_config_for(model: type[BaseModel]) -> dict[str, Any]:
    """The ``output_config`` fragment that constrains a response to ``model``.

    Note this is ``output_config.format``, not the deprecated top-level
    ``output_format`` parameter.
    """
    return {
        "format": {
            "type": "json_schema",
            "schema": to_provider_schema(model),
        }
    }

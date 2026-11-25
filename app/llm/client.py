"""Provider-agnostic structured completion, built on litellm so the model
behind each tier is a config string, not a code change - Claude, GPT,
Ollama/local, Together, Groq, whatever litellm supports. Two tiers are
routed by `settings.llm_cheap_tier_model` / `llm_expensive_tier_model`
(see app/config.py for the model-string format per provider).

No provider's native structured-output/tool-calling is assumed, since not
every provider (especially local/open-source ones) supports it reliably.
Instead: ask for JSON matching a schema in the prompt, parse defensively,
validate against the Pydantic model, and retry with the validation error
fed back to the model if it didn't comply.
"""

import json
import re
import time
from typing import Literal, TypeVar

import litellm
from pydantic import BaseModel, ValidationError

from app.config import settings
from app.llm.observability import log_generation

T = TypeVar("T", bound=BaseModel)

Tier = Literal["cheap", "expensive"]


class LLMStructuredOutputError(RuntimeError):
    """Raised when the model still doesn't produce valid, schema-conforming
    JSON after all retries. Callers should treat this like any other
    extraction failure (route to human review), not crash the pipeline."""


def _model_for_tier(tier: Tier) -> str:
    return settings.llm_cheap_tier_model if tier == "cheap" else settings.llm_expensive_tier_model


def _extract_json(text: str) -> str:
    """Model output is often wrapped in a ```json fence or has leading/trailing
    prose despite instructions. Pull out the first {...} or [...] block."""
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fenced:
        return fenced.group(1).strip()
    brace = re.search(r"[\{\[].*[\}\]]", text, re.DOTALL)
    if brace:
        return brace.group(0)
    return text.strip()


_VALID_JSON_ESCAPES = set('"\\/bfnrtu')


def _repair_invalid_escapes(text: str) -> str:
    """Smaller local models occasionally emit a bare backslash in JSON string
    values (observed in German text - e.g. a legal reference or line break
    the model didn't intend as an escape), which json.loads rejects outright.
    Escapes any backslash not already followed by a valid JSON escape
    character, leaving well-formed JSON untouched."""
    return re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", text)


def _parse_json(raw_text: str) -> dict:
    json_text = _extract_json(raw_text)
    try:
        return json.loads(json_text)
    except json.JSONDecodeError as exc:
        if "escape" not in str(exc).lower():
            raise
        return json.loads(_repair_invalid_escapes(json_text))


def complete_structured(
    *,
    tier: Tier,
    stage: str,
    system_prompt: str,
    user_prompt: str,
    response_model: type[T],
    temperature: float | None = None,
) -> T:
    """Calls the tier's model, asking for JSON matching response_model's
    schema, and returns a validated instance. Raises LLMStructuredOutputError
    if the model can't produce valid output within the retry budget."""
    model = _model_for_tier(tier)
    schema = response_model.model_json_schema()

    full_system_prompt = (
        f"{system_prompt}\n\n"
        "Respond with ONLY a single JSON object matching this schema, no prose, "
        "no markdown fences, no explanation. Inside every JSON string value, a "
        "literal backslash must be written as \\\\ and a literal double-quote as "
        "\\\" - this applies to German text too (e.g. legal references like "
        "\"Sec. 13b UStG\" are fine as plain text; do not introduce a backslash "
        "before letters, spaces, or section signs - only escape characters that "
        "actually need it):\n"
        f"{json.dumps(schema)}"
    )
    messages = [
        {"role": "system", "content": full_system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    last_error: Exception | None = None
    for attempt in range(settings.llm_max_retries + 1):
        start = time.monotonic()
        raw_text = ""
        try:
            kwargs = {
                "model": model,
                "messages": messages,
                "temperature": settings.llm_temperature if temperature is None else temperature,
                "timeout": settings.llm_timeout_seconds,
            }
            if settings.llm_api_base and model.startswith("ollama/"):
                kwargs["api_base"] = settings.llm_api_base

            response = litellm.completion(**kwargs)
            latency = time.monotonic() - start

            raw_text = response.choices[0].message.content or ""
            usage = getattr(response, "usage", None)
            usage_dict = usage.model_dump() if usage is not None and hasattr(usage, "model_dump") else None
            try:
                cost = litellm.completion_cost(completion_response=response)
            except Exception:
                cost = None

            parsed = _parse_json(raw_text)
            result = response_model.model_validate(parsed)

            log_generation(
                stage=stage,
                tier=tier,
                model=model,
                input_messages=messages,
                output_text=raw_text,
                usage=usage_dict,
                cost_usd=cost,
                latency_seconds=latency,
                success=True,
            )
            return result

        except (json.JSONDecodeError, ValidationError) as exc:
            latency = time.monotonic() - start
            last_error = exc
            log_generation(
                stage=stage,
                tier=tier,
                model=model,
                input_messages=messages,
                output_text=raw_text,
                usage=None,
                cost_usd=None,
                latency_seconds=latency,
                success=False,
                error=str(exc),
            )
            messages.append({"role": "assistant", "content": raw_text})
            messages.append(
                {
                    "role": "user",
                    "content": f"That response was not valid JSON matching the schema. Error: {exc}. Reply with corrected JSON only.",
                }
            )
        except Exception as exc:  # transport/provider errors - litellm already retries these internally
            last_error = exc
            break

    raise LLMStructuredOutputError(
        f"Model {model} failed to produce valid structured output for stage={stage} after "
        f"{settings.llm_max_retries + 1} attempt(s): {last_error}"
    )

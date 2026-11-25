"""Thin Langfuse wrapper, plus a lightweight in-process call log. The Langfuse
side is a no-op if no keys are configured - the pipeline runs the same with
or without an account. The in-process log always records (no credentials
needed) so callers like the benchmark runner can pull exact token/cost/
latency numbers per invoice without standing up an observability backend."""

from functools import lru_cache

from app.config import settings

_call_log: list[dict] = []


def drain_calls() -> list[dict]:
    """Returns every LLM call recorded since the last drain, then clears the
    log. Call once before and once after processing one invoice to isolate
    that invoice's calls."""
    global _call_log
    calls, _call_log = _call_log, []
    return calls


@lru_cache(maxsize=1)
def get_langfuse():
    if not settings.langfuse_public_key or not settings.langfuse_secret_key:
        return None
    from langfuse import Langfuse

    return Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key,
        host=settings.langfuse_host,
    )


def log_generation(
    *,
    stage: str,
    tier: str,
    model: str,
    input_messages: list[dict],
    output_text: str,
    usage: dict | None,
    cost_usd: float | None,
    latency_seconds: float,
    success: bool,
    error: str | None = None,
) -> None:
    _call_log.append(
        {
            "stage": stage,
            "tier": tier,
            "model": model,
            "prompt_tokens": (usage or {}).get("prompt_tokens"),
            "completion_tokens": (usage or {}).get("completion_tokens"),
            "total_tokens": (usage or {}).get("total_tokens"),
            "cost_usd": cost_usd,
            "latency_seconds": latency_seconds,
            "success": success,
            "error": error,
        }
    )

    client = get_langfuse()
    if client is None:
        return

    client.generation(
        name=f"{stage}:{tier}",
        model=model,
        input=input_messages,
        output=output_text,
        usage=usage,
        metadata={
            "stage": stage,
            "tier": tier,
            "cost_usd": cost_usd,
            "latency_seconds": latency_seconds,
            "success": success,
            "error": error,
        },
    )

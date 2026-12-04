"""The Gemini models and settings every agent shares."""

import os

from agents import ModelRetrySettings, ModelSettings, retry_policies
from agents.extensions.models.litellm_model import LitellmModel

# LiteLLM routes the call to Gemini. api_key is unused: Vertex AI uses your gcloud credentials.
LITE_MODEL = LitellmModel(model="vertex_ai/gemini-3.5-flash-lite", api_key="unused")
# The Parser, Lead, and Writer. DEV_MODE=1 puts them on flash-lite too, to save credits while developing.
MODEL = LITE_MODEL if os.environ.get("DEV_MODE") else LitellmModel(model="vertex_ai/gemini-3.5-flash", api_key="unused")
# Sub-agents only turn tool results into findings: the cheaper model is enough.
SUBAGENT_MODEL = LITE_MODEL
# The GCP project billed for Gemini. Set VERTEXAI_PROJECT to use another one.
PROJECT = os.environ.get("VERTEXAI_PROJECT", "agenticai-509716")
# Busy shared Vertex capacity answers 429 "Resource exhausted": retry it (and timeouts, 5xx, and
# network errors) up to 4 times with exponential backoff, waiting about 2, 4, 8, then 16 s with
# jitter. The SDK runs these retries and turns LiteLLM's own retries off after the first attempt.
RETRY_STATUSES = (408, 429, 500, 502, 503, 504)
RETRY = ModelRetrySettings(
    max_retries=4,
    backoff={"initial_delay": 2, "multiplier": 2, "max_delay": 20, "jitter": True},
    policy=retry_policies.any(retry_policies.http_status(RETRY_STATUSES), retry_policies.network_error()),
)
# A stalled model call would hang the page: give up on one attempt after 90 s.
SETTINGS = ModelSettings(
    extra_args={"vertex_project": PROJECT, "vertex_location": "global", "timeout": 90, "num_retries": 0},
    retry=RETRY,
)


# Each sub-agent's tool returns the same data on every call (it reads the trip from the run), so a
# second call can't help: it is told to answer instead. One Weather eval run hit the 6-turn limit.
REPEAT_CALL = "You already have this tool's data from your first call. Do not call it again: give your answer now."


def first_call(ctx, tool: str) -> bool:
    """Count a call of `tool` on the run (ctx.context.tool_calls) and say whether it is the first."""
    calls = getattr(ctx.context, "tool_calls", None)
    if calls is None:
        calls = {}
        setattr(ctx.context, "tool_calls", calls)
    calls[tool] = calls.get(tool, 0) + 1
    return calls[tool] == 1


def keep_tool_data(ctx, slot: str, data: dict) -> None:
    """Keep a sub-agent tool's full data on the run (ctx.context.tool_data[slot]), for the code that
    fills its findings' raw fields after the model answers (finish_weather, finish_money, finish_guide)."""
    store = getattr(ctx.context, "tool_data", None)
    if store is None:
        store = {}
        setattr(ctx.context, "tool_data", store)
    store[slot] = data

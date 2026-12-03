"""The Gemini models and settings every agent shares."""

import os

from agents import ModelSettings
from agents.extensions.models.litellm_model import LitellmModel

# LiteLLM routes the call to Gemini. api_key is unused: Vertex AI uses your gcloud credentials.
LITE_MODEL = LitellmModel(model="vertex_ai/gemini-3.5-flash-lite", api_key="unused")
# The Parser, Lead, and Writer. DEV_MODE=1 puts them on flash-lite too, to save credits while developing.
MODEL = LITE_MODEL if os.environ.get("DEV_MODE") else LitellmModel(model="vertex_ai/gemini-3.5-flash", api_key="unused")
# Sub-agents only turn tool results into findings: the cheaper model is enough.
SUBAGENT_MODEL = LITE_MODEL
# The GCP project billed for Gemini. Set VERTEXAI_PROJECT to use another one.
PROJECT = os.environ.get("VERTEXAI_PROJECT", "agenticai-509716")
# A stalled model call would hang the page: give up after 90 s, and retry twice.
SETTINGS = ModelSettings(
    extra_args={"vertex_project": PROJECT, "vertex_location": "global", "timeout": 90, "num_retries": 2}
)

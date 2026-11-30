"""Mistral Chat Completions (same request shape as OpenAI, incl. json_schema)."""

from __future__ import annotations

from .openai import ChatCompletionsClient


class MistralClient(ChatCompletionsClient):
    provider = "mistral"
    provider_label = "Mistral"
    url = "https://api.mistral.ai/v1/chat/completions"

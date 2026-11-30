"""LLM layer: pick the client for the current configuration."""

from __future__ import annotations

from typing import Optional

import httpx

from ..config import Config
from .base import LLMClient, LLMError
from .mistral import MistralClient
from .mock import MockLLMClient
from .openai import OpenAIClient

__all__ = ["LLMClient", "LLMError", "create_llm_client"]

_PROVIDERS = {"openai": OpenAIClient, "mistral": MistralClient}


def create_llm_client(config: Config, http: Optional[httpx.AsyncClient] = None) -> Optional[LLMClient]:
    """Real provider when a key is set, the mock in dev mode, otherwise None (no-AI mode)."""
    if config.llm_api_key:
        return _PROVIDERS[config.llm_provider](config.llm_api_key, config.llm_model, http=http)
    if config.use_mock_llm:
        return MockLLMClient()
    return None

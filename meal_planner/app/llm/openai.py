"""OpenAI Chat Completions over plain httpx (no SDK)."""

from __future__ import annotations

import logging
from typing import Any, Optional

import httpx

from ..config import DEFAULT_MODELS
from ..schemas import RecipeRequest
from . import prompts
from .base import LLMClient, LLMError

logger = logging.getLogger(__name__)

TIMEOUT_S = 60.0


class ChatCompletionsClient(LLMClient):
    """Shared by OpenAI and Mistral: both speak the same chat-completions dialect."""

    url: str = ""
    temperature: float = 0.7

    def __init__(self, api_key: str, model: str = "", http: httpx.AsyncClient | None = None) -> None:
        super().__init__()
        if not api_key:
            raise ValueError("api_key is required")
        self._api_key = api_key
        self.model = model or DEFAULT_MODELS[self.provider]
        self._http = http

    def __repr__(self) -> str:  # never show the key
        return f"{type(self).__name__}(model={self.model!r})"

    def _payload(
        self,
        messages: list[dict[str, str]],
        schema: Optional[dict[str, Any]] = None,
        temperature: Optional[float] = None,
    ) -> dict[str, Any]:
        return {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "recipe",
                    "schema": schema if schema is not None else prompts.recipe_json_schema(),
                    "strict": True,
                },
            },
        }

    async def _post(self, payload: dict[str, Any]) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._api_key}"}
        if self._http is not None:
            return await self._http.post(self.url, json=payload, headers=headers, timeout=TIMEOUT_S)
        async with httpx.AsyncClient() as client:
            return await client.post(self.url, json=payload, headers=headers, timeout=TIMEOUT_S)

    async def _complete(
        self,
        messages: list[dict[str, str]],
        req: Optional[RecipeRequest],
        schema: Optional[dict[str, Any]] = None,
        temperature: Optional[float] = None,
    ) -> str:
        try:
            resp = await self._post(self._payload(messages, schema, temperature))
        except httpx.TimeoutException:
            logger.warning("%s request timed out", self.provider)
            raise LLMError("AI neodpověděla včas. Zkuste to prosím znovu.") from None
        except httpx.HTTPError as exc:
            logger.warning("%s request failed: %s", self.provider, type(exc).__name__)
            raise LLMError("Nepodařilo se spojit se službou AI.") from None

        if resp.status_code != 200:
            # Log only status and error code: bodies can echo parts of the key.
            code = ""
            try:
                err = resp.json().get("error")
                if isinstance(err, dict):
                    code = str(err.get("code") or err.get("type") or "")
            except ValueError:
                pass
            logger.warning("%s returned HTTP %s %s", self.provider, resp.status_code, code)
            if resp.status_code in (401, 403):
                raise LLMError("Služba AI odmítla API klíč. Zkontrolujte ho v konfiguraci doplňku.")
            if resp.status_code == 429:
                raise LLMError("Služba AI je přetížená nebo je vyčerpaný limit. Zkuste to později.")
            raise LLMError()

        try:
            message = resp.json()["choices"][0]["message"]
        except (ValueError, KeyError, IndexError, TypeError):
            logger.warning("%s returned an unexpected response shape", self.provider)
            raise LLMError() from None
        if message.get("refusal"):
            logger.warning("%s refused the request", self.provider)
            raise LLMError("AI odmítla recept vytvořit. Zkuste upravit zadání.")
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise LLMError()
        return content


class OpenAIClient(ChatCompletionsClient):
    provider = "openai"
    provider_label = "OpenAI"
    url = "https://api.openai.com/v1/chat/completions"

"""LLM client interface and the shared generate -> validate -> retry loop."""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from typing import Callable, Optional

from pydantic import ValidationError

from ..normalize import fold, normalize_name
from ..schemas import FRESH_MEAT_CATEGORY, RecipeDraft, RecipeRequest
from . import prompts

logger = logging.getLogger(__name__)

# Generated recipes may come in slightly under target; the planner's hard rule
# uses the same tolerance.
PROTEIN_TOLERANCE = 0.85


class LLMError(Exception):
    """Generation failed. `str(exc)` is a friendly Czech message, safe to show."""

    def __init__(self, message: str = "Nepodařilo se vytvořit recept pomocí AI. Zkuste to prosím znovu.") -> None:
        super().__init__(message)


class DraftRejected(ValueError):
    """The draft parsed but breaks a request rule; the message goes back to the model."""


def _format_validation_error(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors()[:10]:
        loc = ".".join(str(p) for p in err["loc"]) or "(root)"
        parts.append(f"- {loc}: {err['msg']}")
    return "\n".join(parts)


def disliked_in(recipe, disliked: list[str]) -> list[str]:
    """Disliked ingredients found in the recipe's title or ingredient names."""
    texts = [fold(recipe.title)] + [fold(i.name) for i in recipe.ingredients]
    return [d for d in disliked if fold(d) and any(fold(d) in t for t in texts)]


def check_draft(draft: RecipeDraft, req: RecipeRequest) -> RecipeDraft:
    """Request-specific rules on top of the schema. Raises DraftRejected."""
    problems = []
    taken = {normalize_name(t) for t in req.avoid_titles}
    if normalize_name(draft.title) in taken:
        problems.append(f"- title: \"{draft.title}\" already exists, choose a different recipe")
    if not req.fresh_meat_allowed and draft.is_fresh_meat_fish:
        problems.append("- ingredients: fresh meat or fish (category maso_ryby) is not allowed")
    if draft.protein_per_serving_g < PROTEIN_TOLERANCE * req.protein_target_g:
        problems.append(
            f"- protein_per_serving_g: {draft.protein_per_serving_g} is below the target "
            f"{round(req.protein_target_g)} g"
        )
    if req.max_total_time_mins and draft.total_time_mins > req.max_total_time_mins:
        problems.append(
            f"- prep_time_mins + cook_time_mins: {draft.total_time_mins} exceeds {req.max_total_time_mins}"
        )
    if req.portable and not draft.portable:
        problems.append("- portable: the dish must be easy to take to work (set portable = true)")
    disliked = disliked_in(draft, req.disliked_ingredients)
    if disliked:
        problems.append(f"- ingredients: do not use {', '.join(disliked)}")
    if problems:
        raise DraftRejected("\n".join(problems))
    return draft


def parse_draft(content: str, req: RecipeRequest) -> RecipeDraft:
    """Validate raw model output. Raises ValidationError or DraftRejected."""
    draft = RecipeDraft.model_validate_json(content)
    if draft.meal_type != req.meal_type:
        # Harmless slip: the caller asked for a specific type, so just fix it.
        draft = draft.model_copy(update={"meal_type": req.meal_type})
    return check_draft(draft, req)


class LLMClient(ABC):
    provider: str = ""
    provider_label: str = ""
    model: str = ""

    def __init__(self) -> None:
        # At most one AI call at a time, per client (the app holds one client).
        self._lock = asyncio.Lock()

    @abstractmethod
    async def _complete(self, messages: list[dict[str, str]], req: Optional[RecipeRequest]) -> str:
        """Send the chat messages, return the raw JSON text. Raise LLMError on transport errors.
        `req` is None for imports (the mock uses it to pick a canned answer)."""

    async def _run(
        self,
        messages: list[dict[str, str]],
        req: Optional[RecipeRequest],
        parse: Callable[[str], RecipeDraft],
        failure: str,
    ) -> RecipeDraft:
        """Call the model, validate, and retry once with the errors fed back."""
        async with self._lock:
            for attempt in (1, 2):
                content = await self._complete(messages, req)
                try:
                    return parse(content)
                except ValidationError as exc:
                    error = _format_validation_error(exc)
                except DraftRejected as exc:
                    error = str(exc)
                logger.warning("LLM draft rejected (attempt %d): %s", attempt, error.replace("\n", " "))
                messages = [
                    *messages,
                    {"role": "assistant", "content": content},
                    prompts.retry_message(error),
                ]
            raise LLMError(failure)

    async def generate_recipe(self, req: RecipeRequest) -> RecipeDraft:
        return await self._run(
            prompts.build_messages(req), req, lambda content: parse_draft(content, req),
            "AI vrátila neplatný recept. Zkuste to prosím znovu nebo upravte zadání.",
        )

    async def extract_recipe(self, source_text: str, meal_type: Optional[str] = None) -> RecipeDraft:
        """Turn a recipe the user brought (pasted text or a web page) into a draft.
        Only the schema is enforced: the user chose this dish, so no protein or taste rules."""

        def parse(content: str) -> RecipeDraft:
            draft = RecipeDraft.model_validate_json(content)
            if meal_type and draft.meal_type != meal_type:
                draft = draft.model_copy(update={"meal_type": meal_type})
            return draft

        return await self._run(
            prompts.build_import_messages(source_text, meal_type), None, parse,
            "Z textu se nepodařilo vyčíst recept. Zkontrolujte, že obsahuje suroviny a postup.",
        )

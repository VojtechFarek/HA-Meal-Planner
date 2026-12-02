"""Deterministic offline LLM for tests and dev mode without an API key.

It goes through the same validate/retry loop as the real providers. Pass
`responses` to script raw outputs (e.g. invalid JSON first, to test retry).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from ..normalize import fold, normalize_name
from ..schemas import RecipeRequest
from .base import LLMClient

_CANNED: dict[str, list[dict[str, Any]]] = {
    "breakfast": [
        {
            "title": "Proteinové lívance s tvarohem",
            "main_protein": "mlecne",
            "protein_per_serving_g": 36,
            "calories_per_serving": 480,
            "prep_time_mins": 10,
            "cook_time_mins": 10,
            "tags": ["na sladko", "teplé"],
            "instructions": "1. Smíchejte tvaroh, vejce a vločky.\n2. Na pánvi opečte malé lívance z obou stran.\n3. Podávejte s ovocem.",
            "ingredients": [
                {"name": "Tvaroh odtučněný", "quantity": 400, "unit": "g", "category": "mlecne_vejce"},
                {"name": "Vejce", "quantity": 2, "unit": "ks", "category": "mlecne_vejce"},
                {"name": "Ovesné vločky", "quantity": 80, "unit": "g", "category": "trvanlive"},
                {"name": "Banán", "quantity": 1, "unit": "ks", "category": "zelenina_ovoce"},
            ],
        },
    ],
    "snack": [
        {
            "title": "Řecký jogurt s ořechy",
            "main_protein": "mlecne",
            "protein_per_serving_g": 21,
            "calories_per_serving": 220,
            "prep_time_mins": 3,
            "cook_time_mins": 0,
            "tags": ["rychlé", "bez vaření"],
            "instructions": "1. Jogurt rozdělte do misek.\n2. Posypte nasekanými ořechy.",
            "ingredients": [
                {"name": "Řecký jogurt bílý 0 %", "quantity": 400, "unit": "g", "category": "mlecne_vejce"},
                {"name": "Mandle", "quantity": 30, "unit": "g", "category": "trvanlive"},
            ],
        },
    ],
    "main": [
        {
            "title": "Kuřecí stehenní řízky s kuskusem",
            "main_protein": "kure",
            "protein_per_serving_g": 50,
            "calories_per_serving": 680,
            "prep_time_mins": 10,
            "cook_time_mins": 20,
            "tags": ["rychlé"],
            "fresh": True,
            "instructions": "1. Kuskus zalijte vroucí vodou a nechte 5 minut nabobtnat.\n2. Kuřecí maso osolte a opečte na pánvi.\n3. Podávejte s kuskusem a zeleninou.",
            "ingredients": [
                {"name": "Kuřecí stehenní řízky", "quantity": 450, "unit": "g", "category": "maso_ryby"},
                {"name": "Kuskus", "quantity": 150, "unit": "g", "category": "trvanlive"},
                {"name": "Cuketa", "quantity": 1, "unit": "ks", "category": "zelenina_ovoce"},
            ],
        },
        {
            "title": "Cizrnové kari se skyrem",
            "main_protein": "lusteniny",
            "protein_per_serving_g": 42,
            "calories_per_serving": 700,
            "prep_time_mins": 10,
            "cook_time_mins": 20,
            "tags": ["vegetariánské"],
            "fresh": False,
            "instructions": "1. Osmahněte cibuli s kari kořením.\n2. Přidejte cizrnu a rajčata a duste 15 minut.\n3. Podávejte se skyrem.",
            "ingredients": [
                {"name": "Cizrna sterilovaná", "quantity": 800, "unit": "g", "category": "trvanlive"},
                {"name": "Drcená rajčata", "quantity": 400, "unit": "g", "category": "trvanlive"},
                {"name": "Skyr bílý", "quantity": 300, "unit": "g", "category": "mlecne_vejce"},
                {"name": "Cibule", "quantity": 1, "unit": "ks", "category": "zelenina_ovoce"},
            ],
        },
    ],
}


class MockLLMClient(LLMClient):
    provider = "mock"
    provider_label = "Testovací AI (vývojový režim)"
    model = "mock"

    def __init__(self, responses: Optional[list[str]] = None, delay_s: float = 0.0) -> None:
        super().__init__()
        self._responses = list(responses) if responses is not None else None
        self._delay_s = delay_s
        self.calls: list[list[dict[str, str]]] = []
        self.options: list[dict[str, Any]] = []

    async def _complete(
        self, messages: list[dict[str, str]], req: Optional[RecipeRequest], **options: Any
    ) -> str:
        self.options.append(options)
        self.calls.append(messages)
        if self._delay_s:
            await asyncio.sleep(self._delay_s)
        if self._responses is not None:
            return self._responses.pop(0)
        if req is None:
            return json.dumps(self._imported(messages), ensure_ascii=False)
        return json.dumps(self._canned(req), ensure_ascii=False)

    @staticmethod
    def _imported(messages: list[dict[str, str]]) -> dict[str, Any]:
        """Import: copies the structured source faithfully (title, lines, steps) so tests can
        trace it; unstructured text -> first line as title, one placeholder ingredient."""
        text = next((m["content"] for m in messages if m["role"] == "user" and "<recipe>" in m["content"]),
                    messages[-1]["content"])
        source = text.split("<recipe>", 1)[-1].split("</recipe>", 1)[0].strip()
        lines = [line.strip() for line in source.splitlines()]
        title = next((l[len("Název:"):].strip() for l in lines if l.startswith("Název:")), "")
        if not title:
            title = (lines or [""])[0][:100] or "Importovaný recept"
        ingredients, steps, section = [], [], None
        for line in lines:
            if line.startswith("Suroviny"):
                section = "ing"
            elif line.startswith("Postup"):
                section = "steps"
            elif section == "ing" and line.startswith("- "):
                raw = line[2:]
                ingredients.append({"name": raw[:80].capitalize(), "quantity": 100, "unit": "g",
                                    "category": "ostatni", "source_text": raw})
            elif section == "steps" and line:
                steps.append(line)
        if not ingredients:
            ingredients = [{"name": "Surovina", "quantity": 100, "unit": "g", "category": "ostatni",
                            "source_text": "Surovina"}]
        return {
            "title": title[:100], "meal_type": "main", "servings": 2, "prep_time_mins": 10, "cook_time_mins": 20,
            "protein_per_serving_g": 35, "calories_per_serving": 550, "main_protein": "jine",
            "tags": ["import"], "batch_friendly": False, "portable": False,
            "instructions": "\n".join(steps) or "1. Připravte podle zdroje.", "advance_prep": [],
            "ingredients": ingredients, "source_language": "cs",
        }

    @staticmethod
    def _canned(req: RecipeRequest) -> dict[str, Any]:
        options = _CANNED[req.meal_type]
        if not req.fresh_meat_allowed:
            options = [o for o in options if not o.get("fresh")] or options
        if req.main_protein:
            options = [o for o in options if o["main_protein"] == req.main_protein] or options
        if req.disliked_ingredients:
            def acceptable(option: dict[str, Any]) -> bool:
                names = [fold(i["name"]) for i in option["ingredients"]] + [fold(option["title"])]
                return not any(fold(d) in n for d in req.disliked_ingredients for n in names)

            options = [o for o in options if acceptable(o)] or options
        base = {k: v for k, v in options[0].items() if k != "fresh"}

        taken = {normalize_name(t) for t in req.avoid_titles}
        title, n = base["title"], 2
        while normalize_name(title) in taken:
            title = f"{base['title']} ({n}. varianta)"
            n += 1

        total = base["prep_time_mins"] + base["cook_time_mins"]
        if req.max_total_time_mins and total > req.max_total_time_mins:
            base["cook_time_mins"] = max(0, req.max_total_time_mins - base["prep_time_mins"])

        return {
            **base,
            "title": title,
            "meal_type": req.meal_type,
            "servings": 4 if req.batch_friendly else 2,
            "protein_per_serving_g": max(base["protein_per_serving_g"], round(req.protein_target_g)),
            "batch_friendly": req.batch_friendly,
            "portable": req.portable,
            "advance_prep": [],
        }

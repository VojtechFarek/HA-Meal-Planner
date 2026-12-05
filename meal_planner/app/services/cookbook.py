"""Cookbook search/filter and the form <-> recipe mapping for the editor."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Optional

from pydantic import ValidationError

from ..normalize import fold
from ..schemas import MEAL_TYPES, Recipe, RecipeIn


@dataclass
class RecipeFilter:
    q: str = ""
    meal_type: str = ""
    main_protein: str = ""
    min_protein: Optional[float] = None
    max_time: Optional[int] = None
    favorites: bool = False
    status: str = ""

    @property
    def active(self) -> bool:
        return any([self.q, self.meal_type, self.main_protein, self.min_protein is not None,
                    self.max_time is not None, self.favorites, self.status])


def filter_recipes(recipes: Iterable[Recipe], f: RecipeFilter) -> list[Recipe]:
    needle = fold(f.q) if f.q.strip() else ""
    result = []
    for r in recipes:
        if f.meal_type and f.meal_type not in r.meal_types:
            continue
        if f.main_protein and r.main_protein != f.main_protein:
            continue
        if f.min_protein is not None and r.protein_per_serving_g < f.min_protein:
            continue
        if f.max_time is not None and r.total_time_mins > f.max_time:
            continue
        if f.favorites and not r.is_favorite:
            continue
        if f.status == "hidden":
            if not r.hidden:
                continue
        elif f.status and r.status != f.status:
            continue
        if needle and needle not in fold(r.title) and not any(needle in fold(i.name) for i in r.ingredients):
            continue
        result.append(r)
    return result


# --- Editor form -------------------------------------------------------------------------

FIELD_LABELS = {
    "title": "Název",
    "meal_type": "Typ jídla",
    "also_meal_types": "Hodí se také jako",
    "servings": "Počet porcí",
    "prep_time_mins": "Příprava",
    "cook_time_mins": "Vaření",
    "protein_per_serving_g": "Bílkoviny na porci",
    "calories_per_serving": "Kalorie na porci",
    "main_protein": "Hlavní bílkovina",
    "tags": "Štítky",
    "instructions": "Postup",
    "notes": "Poznámky",
    "rating": "Hodnocení",
    "ingredients": "Suroviny",
    "advance_prep": "Příprava předem",
    "name": "název",
    "quantity": "množství",
    "unit": "jednotka",
    "category": "kategorie",
    "action": "úkon",
    "hours_before": "hodin předem",
}


def recipe_to_form(recipe: Optional[RecipeIn] = None, **defaults: Any) -> dict[str, Any]:
    """Template-friendly values for the editor."""
    if recipe is None:
        values = {
            "title": "", "meal_type": "main", "servings": 2, "prep_time_mins": 10, "cook_time_mins": 20,
            "protein_per_serving_g": "", "calories_per_serving": "", "main_protein": "jine",
            "tags": "", "batch_friendly": False, "portable": False, "instructions": "", "notes": "", "rating": "",
            "is_favorite": False, "also_meal_types": [],
            "ingredients": [{"name": "", "quantity": "", "unit": "g", "category": "zelenina_ovoce", "source_text": ""}],
            "advance_prep": [],
        }
        values.update(defaults)
        return values
    return {
        "title": recipe.title,
        "meal_type": recipe.meal_type,
        "servings": recipe.servings,
        "prep_time_mins": recipe.prep_time_mins,
        "cook_time_mins": recipe.cook_time_mins,
        "protein_per_serving_g": _num_str(recipe.protein_per_serving_g),
        "calories_per_serving": recipe.calories_per_serving,
        "main_protein": recipe.main_protein,
        "tags": ", ".join(recipe.tags),
        "batch_friendly": recipe.batch_friendly,
        "portable": recipe.portable,
        "instructions": recipe.instructions,
        "notes": recipe.notes,
        "rating": recipe.rating or "",
        "is_favorite": recipe.is_favorite,
        "also_meal_types": list(recipe.also_meal_types or []),
        "ingredients": [
            {"name": i.name, "quantity": _num_str(i.quantity), "unit": i.unit, "category": i.category,
             "source_text": getattr(i, "source_text", "") or ""}
            for i in recipe.ingredients
        ],
        "advance_prep": [p.model_dump() for p in recipe.advance_prep],
    }


def _num_str(value: float) -> str:
    return f"{value:g}".replace(".", ",")


def _number(raw: str) -> Any:
    raw = (raw or "").strip().replace(" ", "").replace(",", ".")
    return raw if raw else None


def form_to_values(form: Any) -> dict[str, Any]:
    """Raw submitted values (strings), kept for re-rendering the form on errors."""
    get = lambda key: (form.get(key) or "").strip()  # noqa: E731
    names = form.getlist("ing_name")
    # The source wording of an imported amount rides along in a hidden field (one per row).
    sources = list(form.getlist("ing_source")) + [""] * len(names)
    ingredients = [
        {"name": n.strip(), "quantity": q.strip(), "unit": u, "category": c, "source_text": s.strip()[:150]}
        for n, q, u, c, s in zip(
            names, form.getlist("ing_quantity"),
            form.getlist("ing_unit"), form.getlist("ing_category"), sources,
        )
        if n.strip() or q.strip()
    ]
    advance_prep = [
        {"action": a.strip(), "hours_before": h.strip()}
        for a, h in zip(form.getlist("prep_action"), form.getlist("prep_hours"))
        if a.strip() or h.strip()
    ]
    return {
        "title": get("title"),
        "meal_type": get("meal_type"),
        "servings": get("servings"),
        "prep_time_mins": get("prep_time_mins"),
        "cook_time_mins": get("cook_time_mins"),
        "protein_per_serving_g": get("protein_per_serving_g"),
        "calories_per_serving": get("calories_per_serving"),
        "main_protein": get("main_protein"),
        "tags": get("tags"),
        "batch_friendly": form.get("batch_friendly") == "on",
        "portable": form.get("portable") == "on",
        "instructions": (form.get("instructions") or "").replace("\r\n", "\n").strip(),
        "notes": (form.get("notes") or "").replace("\r\n", "\n").strip(),
        "rating": get("rating"),
        "is_favorite": form.get("is_favorite") == "on",
        "also_meal_types": [t for t in form.getlist("also_meal_types") if t in MEAL_TYPES],
        "ingredients": ingredients,
        "advance_prep": advance_prep,
    }


def values_to_recipe(values: dict[str, Any]) -> tuple[Optional[RecipeIn], list[str]]:
    """Validate form values. Returns (recipe, []) or (None, Czech error messages)."""
    data = {
        **values,
        "servings": _number(values["servings"]),
        "prep_time_mins": _number(values["prep_time_mins"]) or 0,
        "cook_time_mins": _number(values["cook_time_mins"]) or 0,
        "protein_per_serving_g": _number(values["protein_per_serving_g"]) or 0,
        "calories_per_serving": _number(values["calories_per_serving"]) or 0,
        "tags": [t for t in values["tags"].split(",") if t.strip()],
        "rating": _number(values["rating"]),
        "ingredients": [{**i, "quantity": _number(i["quantity"])} for i in values["ingredients"]],
        "advance_prep": [{**p, "hours_before": _number(p["hours_before"])} for p in values["advance_prep"]],
    }
    try:
        return RecipeIn.model_validate(data), []
    except ValidationError as exc:
        return None, _czech_errors(exc)


def _czech_errors(exc: ValidationError) -> list[str]:
    messages = []
    for err in exc.errors():
        loc = err["loc"]
        parts = []
        for part in loc:
            if isinstance(part, int):
                parts.append(f"řádek {part + 1}")
            else:
                parts.append(FIELD_LABELS.get(str(part), str(part)))
        where = " – ".join(parts) or "Recept"
        if loc == ("ingredients",) and err["type"] == "too_short":
            text = "Suroviny: přidejte alespoň jednu surovinu."
        else:
            text = f"{where}: neplatná nebo chybějící hodnota."
        if text not in messages:
            messages.append(text)
    return messages

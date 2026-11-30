"""Shopping list: aggregation, rounding, formatting and the Rohlik export (SPEC §7.6, §7.7)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Mapping, Optional, Sequence

from ..normalize import fold, ingredient_key, normalize_name
from ..repositories.slots import Slot
from ..schemas import Person, Recipe
from .batch import shopping_scale

CATEGORY_ORDER = (
    "maso_ryby", "mlecne_vejce", "zelenina_ovoce", "pecivo", "mrazene", "trvanlive", "ostatni",
)
EXPORT_HEADINGS = {
    "maso_ryby": "Maso a ryby",
    "mlecne_vejce": "Mléčné výrobky a vejce",
    "zelenina_ovoce": "Zelenina a ovoce",
    "pecivo": "Pečivo",
    "mrazene": "Mražené",
    "trvanlive": "Trvanlivé",
    "ostatni": "Ostatní",
}
EXPORT_INTRO = "Prosím přidej do košíku tyto položky:"


def round_quantity(quantity: float, unit: str) -> float:
    """g/ml to the nearest 10 (at least 10); ks up to a whole number."""
    if unit == "ks":
        return float(math.ceil(quantity - 1e-9))
    return float(max(10, int(quantity / 10 + 0.5) * 10))


def format_quantity(quantity: float, unit: str) -> str:
    """'400 g', '1,2 kg', '1,25 l', '12 ks' (Czech decimal comma)."""
    if unit in ("g", "ml") and quantity >= 1000:
        big_unit = "kg" if unit == "g" else "l"
        text = f"{quantity / 1000:.2f}".rstrip("0").rstrip(".")
        return f"{text.replace('.', ',')} {big_unit}"
    text = f"{quantity:.2f}".rstrip("0").rstrip(".")
    return f"{text.replace('.', ',')} {unit}"


def display_name(name: str) -> str:
    name = " ".join(name.split())
    return name[:1].upper() + name[1:]


@dataclass
class ShoppingLine:
    key: str
    name: str
    quantity: float  # summed, unrounded
    unit: str
    category: str
    brand: Optional[str] = None
    in_fridge: bool = False
    warning: Optional[str] = None

    @property
    def final_quantity(self) -> float:
        return round_quantity(self.quantity, self.unit)

    @property
    def quantity_text(self) -> str:
        return format_quantity(self.final_quantity, self.unit)

    @property
    def normalized_name(self) -> str:
        return normalize_name(self.name)


def scaled_recipes(
    slots: Iterable[Slot],
    recipes: Mapping[int, Recipe],
    persons: Sequence[Person],
    leftover_counts: Mapping[int, int],
) -> list[tuple[Recipe, float]]:
    """(recipe, ingredient multiplier) for every cooked slot. Leftover slots buy nothing;
    a source buys for itself plus all its leftovers, wherever they fall."""
    result = []
    for slot in slots:
        if slot.is_leftover or slot.recipe_id is None:
            continue
        recipe = recipes.get(slot.recipe_id)
        if recipe is None:
            continue
        scale = shopping_scale(leftover_counts.get(slot.id, 0), persons) / recipe.servings
        result.append((recipe, scale))
    return result


def aggregate(
    scaled: Iterable[tuple[Recipe, float]],
    staples: Iterable[str] = (),
    brands: Optional[Mapping[str, str]] = None,
) -> list[ShoppingLine]:
    """Merge ingredients by normalized name + unit (different units stay separate lines),
    drop staples, attach brands, sort by category then name."""
    skip = {normalize_name(s) for s in staples}
    brands = {normalize_name(k): v for k, v in (brands or {}).items()}
    lines: dict[str, ShoppingLine] = {}
    for recipe, scale in scaled:
        for ing in recipe.ingredients:
            name = normalize_name(ing.name)
            if not name or name in skip:
                continue
            key = ingredient_key(ing.name, ing.unit)
            line = lines.get(key)
            if line is None:
                lines[key] = ShoppingLine(
                    key=key,
                    name=display_name(ing.name),
                    quantity=ing.quantity * scale,
                    unit=ing.unit,
                    category=ing.category,
                    brand=brands.get(name),
                )
            else:
                line.quantity += ing.quantity * scale
    order = {c: i for i, c in enumerate(CATEGORY_ORDER)}
    return sorted(lines.values(), key=lambda l: (order.get(l.category, 99), fold(l.name), l.unit))


def group_by_category(lines: Iterable[ShoppingLine]) -> list[tuple[str, list[ShoppingLine]]]:
    groups: dict[str, list[ShoppingLine]] = {}
    for line in lines:
        groups.setdefault(line.category, []).append(line)
    return [(c, groups[c]) for c in CATEGORY_ORDER if c in groups]


def export_text(lines: Iterable[ShoppingLine]) -> str:
    """The exact text pasted into Rohlik's AI assistant. Lines marked 'Mám doma' are left out."""
    to_buy = [l for l in lines if not l.in_fridge]
    parts = [EXPORT_INTRO]
    for category, group in group_by_category(to_buy):
        block = [EXPORT_HEADINGS[category]]
        for line in group:
            text = f"- {line.name} – {line.quantity_text}"
            if line.brand:
                text += f" (preferuji: {line.brand})"
            block.append(text)
        parts.append("\n".join(block))
    return "\n\n".join(parts)

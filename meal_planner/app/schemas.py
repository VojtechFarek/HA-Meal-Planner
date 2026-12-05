"""Pydantic models and domain enums (SPEC §6)."""

from __future__ import annotations

import re
from typing import Annotated, Literal, Optional, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

# --- Enums --------------------------------------------------------------------

MealType = Literal["breakfast", "main", "snack", "light"]  # light: cold/quick dinner
SlotType = Literal["breakfast", "snack_am", "lunch", "snack_pm", "dinner"]
Unit = Literal["g", "ml", "ks"]
IngredientCategory = Literal[
    "maso_ryby", "mlecne_vejce", "zelenina_ovoce", "pecivo", "trvanlive", "mrazene", "ostatni"
]
MainProtein = Literal[
    "kure", "kruta", "hovezi", "veprove", "ryba", "vejce", "mlecne", "lusteniny", "rostlinne", "jine"
]
RecipeStatus = Literal["draft", "saved"]
RecipeSource = Literal["seed", "manual", "ai"]

MEAL_TYPES: tuple[str, ...] = get_args(MealType)
SLOT_TYPES: tuple[str, ...] = get_args(SlotType)  # in day order
UNITS: tuple[str, ...] = get_args(Unit)
INGREDIENT_CATEGORIES: tuple[str, ...] = get_args(IngredientCategory)
MAIN_PROTEINS: tuple[str, ...] = get_args(MainProtein)

SLOT_MEAL_TYPE: dict[str, str] = {
    "breakfast": "breakfast",
    "snack_am": "snack",
    "lunch": "main",
    "snack_pm": "snack",
    "dinner": "main",
}

DinnerStyle = Literal["main", "light"]
NOTIFY_SERVICE_RE = re.compile(r"^notify\.[a-z0-9_]+$")


def slot_meal_type(slot_type: str, dinner_style: str = "main") -> str:
    """Meal type a slot accepts; dinner follows the household's dinner style."""
    if slot_type == "dinner" and dinner_style == "light":
        return "light"
    return SLOT_MEAL_TYPE[slot_type]


FRESH_MEAT_CATEGORY = "maso_ryby"


# --- Recipes ------------------------------------------------------------------

def _text(max_length: int, min_length: int = 0):
    return Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=min_length, max_length=max_length)
    ]


class DraftIngredient(BaseModel):
    """An ingredient as the AI returns it for a generated recipe."""

    model_config = ConfigDict(extra="forbid")

    name: _text(80, 1)
    quantity: float = Field(gt=0, le=100_000)
    unit: Unit
    category: IngredientCategory


class Ingredient(DraftIngredient):
    """A stored ingredient. `source_text` keeps the original wording of an imported
    amount that had to be converted (e.g. "2 lžíce olivového oleje"); empty otherwise."""

    source_text: _text(150) = ""



class AdvancePrep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: _text(120, 1)
    hours_before: int = Field(ge=1, le=72)



class RecipeContent(BaseModel):
    """Fields shared by user-edited recipes and AI drafts."""

    model_config = ConfigDict(extra="forbid")

    title: _text(100, 1)
    meal_type: MealType
    servings: int = Field(ge=1, le=12)
    prep_time_mins: int = Field(ge=0, le=600)
    cook_time_mins: int = Field(ge=0, le=1440)
    protein_per_serving_g: float = Field(ge=0, le=300)
    calories_per_serving: int = Field(ge=0, le=5000)
    main_protein: MainProtein
    tags: list[str] = Field(max_length=10)
    batch_friendly: bool
    portable: bool = False  # can be taken to work (box, jar, sandwich)
    instructions: _text(20000)
    advance_prep: list[AdvancePrep] = Field(max_length=10)
    ingredients: list[Ingredient] = Field(min_length=1, max_length=60)


    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, tags: list[str]) -> list[str]:
        seen: list[str] = []
        for tag in tags:
            tag = " ".join(tag.split()).lower()[:30]
            if tag and tag not in seen:
                seen.append(tag)
        return seen

    @property
    def total_time_mins(self) -> int:
        return self.prep_time_mins + self.cook_time_mins

    @property
    def is_fresh_meat_fish(self) -> bool:
        return any(i.category == FRESH_MEAT_CATEGORY for i in self.ingredients)


class RecipeIn(RecipeContent):
    """A recipe as created or edited by the user (and the seed file)."""

    notes: str = Field(default="", max_length=4000)
    rating: Optional[int] = Field(default=None, ge=1, le=5)
    is_favorite: bool = False
    # Other meal types the recipe also fits (e.g. a yogurt bowl: breakfast + snack).
    also_meal_types: list[MealType] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def _clean_also_meal_types(self) -> "RecipeIn":
        cleaned = [t for t in MEAL_TYPES if t in self.also_meal_types and t != self.meal_type]
        if cleaned != self.also_meal_types:
            object.__setattr__(self, "also_meal_types", cleaned)
        return self

    @property
    def meal_types(self) -> list[str]:
        """Primary meal type first, then the extra ones."""
        return [self.meal_type, *[t for t in (self.also_meal_types or []) if t != self.meal_type]]


class Recipe(RecipeIn):
    id: int
    status: RecipeStatus
    source: RecipeSource
    created_at: str
    updated_at: str
    # Set from the planner/recipe page, not the editor (editing keeps it as is).
    hidden: bool = False


# --- LLM I/O ------------------------------------------------------------------

class RecipeDraft(RecipeContent):
    """What the LLM must return. Every field is required (strict JSON schema)."""

    ingredients: list[DraftIngredient] = Field(min_length=1, max_length=60)


class ImportIngredient(DraftIngredient):
    source_text: _text(300)  # the source line, verbatim


class ImportDraft(RecipeContent):
    """What the LLM returns for an imported recipe (strict JSON schema)."""

    ingredients: list[ImportIngredient] = Field(min_length=1, max_length=60)
    source_language: _text(10)  # ISO 639-1 of the source, e.g. "cs", "en"


class RecipeRequest(BaseModel):
    meal_type: MealType
    protein_target_g: float = Field(gt=0, le=300, description="per 1 serving")
    main_protein: Optional[MainProtein] = None
    avoid_main_proteins: list[MainProtein] = Field(default_factory=list)
    fresh_meat_allowed: bool = True
    max_total_time_mins: Optional[int] = Field(default=None, ge=5, le=600)
    hint: str = Field(default="", max_length=300)
    avoid_titles: list[str] = Field(default_factory=list)
    batch_friendly: bool = False  # cook once, eat over several days (servings 4)
    portable: bool = False  # must be easy to take to work
    food_style: str = Field(default="", max_length=300)
    disliked_ingredients: list[str] = Field(default_factory=list)


# --- Persons & settings ---------------------------------------------------------

class Person(BaseModel):
    id: int
    name: _text(40, 1)
    daily_protein_target_g: int = Field(gt=0, le=500)
    portion_factor: float = Field(gt=0, le=5)


# Light (cold) dinners carry less protein, so lunch carries more.
LIGHT_DINNER_SLOT_PROTEIN_SHARE: dict[str, float] = {
    "breakfast": 0.25,
    "snack_am": 0.10,
    "lunch": 0.35,
    "snack_pm": 0.10,
    "dinner": 0.20,
}
DEFAULT_SLOT_PROTEIN_SHARE: dict[str, float] = {
    "breakfast": 0.25,
    "snack_am": 0.10,
    "lunch": 0.25,
    "snack_pm": 0.10,
    "dinner": 0.30,
}
DEFAULT_ORDER_WARNING_DAYS: dict[str, int] = {
    "maso_ryby": 3,
    "pecivo": 3,
    "mlecne_vejce": 7,
    "zelenina_ovoce": 7,
    "trvanlive": 30,
    "mrazene": 30,
    "ostatni": 30,
}

DEFAULT_FOOD_STYLE = (
    "Běžná, známá jídla, která chutnají i vybíravým: česká i mezinárodní domácí kuchyně "
    "(tortilly, sendviče, těstoviny, kuře s rýží, guláš). Žádné exotické ani vyloženě „fitness“ recepty."
)


class HouseholdSettings(BaseModel):
    """Settings edited in the Preferences tab (stored per key in `settings`)."""

    model_config = ConfigDict(extra="ignore")

    fridge_max_fresh_meat_per_week: int = Field(default=3, ge=0, le=21)
    leftover_max_days: int = Field(default=3, ge=1, le=7)
    no_repeat_days: int = Field(default=7, ge=0, le=60)
    # Breakfasts and snacks: keep the same recipe this many days in a row (1 = change daily).
    # A run also ends between work days and days off (see work_days).
    small_meal_run_days: int = Field(default=3, ge=1, le=7)
    new_ai_recipes_per_week: int = Field(default=2, ge=0, le=14)
    # None = automatic: chosen by dinner_style (see effective_slot_protein_share).
    slot_protein_share: Optional[dict[SlotType, float]] = None
    dinner_style: DinnerStyle = "main"
    # Plan next week automatically (weekday 0 = Monday, local hour) and notify via HA.
    auto_plan_enabled: bool = False
    auto_plan_weekday: int = Field(default=6, ge=0, le=6)
    auto_plan_hour: int = Field(default=18, ge=0, le=23)
    notify_service: str = Field(default="", max_length=100)  # e.g. notify.mobile_app_telefon
    order_warning_days: dict[IngredientCategory, int] = Field(
        default_factory=lambda: dict(DEFAULT_ORDER_WARNING_DAYS)
    )
    # Weekdays (0 = Monday) when there is time to cook. On other days the
    # generator plans leftovers from a batch, or a quick meal. Empty = every day.
    cooking_days: list[int] = Field(default_factory=lambda: [2, 5, 6])
    quick_meal_max_mins: int = Field(default=20, ge=5, le=120)
    batch_max_leftovers: int = Field(default=2, ge=1, le=5)
    food_style: str = Field(default=DEFAULT_FOOD_STYLE, max_length=300)
    disliked_ingredients: list[str] = Field(default_factory=list, max_length=30)
    work_days: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])
    portable_breakfast_on_work_days: bool = True

    @field_validator("cooking_days", "work_days")
    @classmethod
    def _check_days(cls, days: list[int]) -> list[int]:
        if any(d < 0 or d > 6 for d in days):
            raise ValueError("cooking_days must be weekdays 0-6")
        return sorted(set(days))

    @field_validator("disliked_ingredients")
    @classmethod
    def _clean_disliked(cls, items: list[str]) -> list[str]:
        result: list[str] = []
        for item in items:
            item = " ".join(item.split()).lower()[:40]
            if item and item not in result:
                result.append(item)
        return result

    @field_validator("notify_service")
    @classmethod
    def _check_notify(cls, value: str) -> str:
        value = value.strip()
        if value and not NOTIFY_SERVICE_RE.match(value):
            raise ValueError("notify_service must look like notify.mobile_app_name")
        return value

    @field_validator("food_style")
    @classmethod
    def _strip_style(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _check_maps(self) -> "HouseholdSettings":
        share = self.slot_protein_share
        if share is not None:
            if set(share) != set(SLOT_TYPES):
                raise ValueError("slot_protein_share must have a value for every slot")
            if any(v < 0 or v > 1 for v in share.values()):
                raise ValueError("slot_protein_share values must be between 0 and 1")
            if abs(sum(share.values()) - 1.0) > 0.011:
                raise ValueError("slot_protein_share values must add up to 1")
        days = self.order_warning_days
        if set(days) != set(INGREDIENT_CATEGORIES):
            raise ValueError("order_warning_days must have a value for every category")
        if any(v < 0 or v > 365 for v in days.values()):
            raise ValueError("order_warning_days values must be between 0 and 365")
        return self

    @property
    def effective_slot_protein_share(self) -> dict[str, float]:
        if self.slot_protein_share is not None:
            return dict(self.slot_protein_share)
        if self.dinner_style == "light":
            return dict(LIGHT_DINNER_SLOT_PROTEIN_SHARE)
        return dict(DEFAULT_SLOT_PROTEIN_SHARE)

    @property
    def main_slots(self) -> tuple[str, ...]:
        """Slots that take main dishes (and therefore batches and leftovers)."""
        return ("lunch",) if self.dinner_style == "light" else ("lunch", "dinner")

    def meal_type_for(self, slot_type: str) -> str:
        return slot_meal_type(slot_type, self.dinner_style)

"""Ingredient name normalization shared by shopping, staples, brands and orders."""

import unicodedata


def normalize_name(name: str) -> str:
    """Lowercase, trimmed, with runs of whitespace collapsed to one space."""
    return " ".join(name.split()).lower()


def ingredient_key(name: str, unit: str) -> str:
    return f"{normalize_name(name)}|{unit}"


def fold(text: str) -> str:
    """For search only: normalized and without diacritics ('Kuřecí' -> 'kureci')."""
    decomposed = unicodedata.normalize("NFKD", normalize_name(text))
    return "".join(c for c in decomposed if not unicodedata.combining(c))

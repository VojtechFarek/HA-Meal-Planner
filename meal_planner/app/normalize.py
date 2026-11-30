"""Ingredient name normalization shared by shopping, staples, brands and orders."""


def normalize_name(name: str) -> str:
    """Lowercase, trimmed, with runs of whitespace collapsed to one space."""
    return " ".join(name.split()).lower()


def ingredient_key(name: str, unit: str) -> str:
    return f"{normalize_name(name)}|{unit}"

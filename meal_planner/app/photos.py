"""Recipe photos stored as files in <data_dir>/photos/<recipe_id>.<ext>.

The browser shrinks photos before upload (app.js), so files stay small without
an image library. The server only checks size and the file signature.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

MAX_BYTES = 8 * 1024 * 1024

_SIGNATURES = {
    "jpg": (b"\xff\xd8\xff",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "webp": (b"RIFF",),  # + "WEBP" at offset 8, checked below
}
CONTENT_TYPES = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


class PhotoError(ValueError):
    """Czech message, safe to show."""


def detect_type(data: bytes) -> Optional[str]:
    if data.startswith(_SIGNATURES["jpg"]):
        return "jpg"
    if data.startswith(_SIGNATURES["png"]):
        return "png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    return None


class PhotoStore:
    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)

    def _existing(self, recipe_id: int) -> Optional[Path]:
        for ext in CONTENT_TYPES:
            path = self.directory / f"{int(recipe_id)}.{ext}"
            if path.is_file():
                return path
        return None

    def get(self, recipe_id: int) -> Optional[tuple[Path, str]]:
        path = self._existing(recipe_id)
        if path is None:
            return None
        return path, CONTENT_TYPES[path.suffix.lstrip(".")]

    def save(self, recipe_id: int, data: bytes) -> None:
        if len(data) > MAX_BYTES:
            raise PhotoError("Fotka je moc velká (max. 8 MB).")
        ext = detect_type(data)
        if ext is None:
            raise PhotoError("Tohle není podporovaný obrázek (JPEG, PNG nebo WebP).")
        self.directory.mkdir(parents=True, exist_ok=True)
        self.delete(recipe_id)
        tmp = self.directory / f"{int(recipe_id)}.{ext}.tmp"
        tmp.write_bytes(data)
        tmp.replace(self.directory / f"{int(recipe_id)}.{ext}")

    def delete(self, recipe_id: int) -> None:
        path = self._existing(recipe_id)
        if path is not None:
            path.unlink(missing_ok=True)

    def versions(self) -> dict[int, int]:
        """recipe_id -> mtime, for cache-busting image URLs."""
        result: dict[int, int] = {}
        if not self.directory.is_dir():
            return result
        for path in self.directory.iterdir():
            stem, _, ext = path.name.partition(".")
            if ext in CONTENT_TYPES and stem.isdigit():
                result[int(stem)] = int(path.stat().st_mtime)
        return result

"""Accent-insensitive helpers for user-facing text searches."""

import unicodedata

from sqlalchemy import func
from sqlalchemy.sql.elements import ColumnElement


_ACCENT_GROUPS = {
    "a": "áàâäãåāăąǎȁȃȧạảấầẩẫậắằẳẵặ",
    "c": "çćĉċč",
    "d": "ďđ",
    "e": "éèêëēĕėęěẻẽẹếềểễệ",
    "i": "íìîïĩīĭįỉị",
    "n": "ñńņňṋ",
    "o": "óòôöõøōŏőơǒǫǭỏọốồổỗộớờởỡợ",
    "r": "ŕŗř",
    "s": "śŝşšș",
    "t": "ţťț",
    "u": "úùûüũūŭůűųưủụứừửữự",
    "y": "ýÿŷỳỵỷỹ",
    "z": "źżž",
}
_ACCENT_SOURCE = "".join(chars for chars in _ACCENT_GROUPS.values())
_ACCENT_TARGET = "".join(base * len(chars) for base, chars in _ACCENT_GROUPS.items())


def normalize_search_text(value: str) -> str:
    decomposed = unicodedata.normalize("NFD", value).casefold()
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def accent_insensitive_contains(column: ColumnElement, value: str) -> ColumnElement:
    """Build a PostgreSQL expression matching text regardless of accents."""
    # PostgreSQL translate() folds all accented letters in one SQL call.
    # Building nested replace() calls here made SQLAlchemy's expression tree
    # excessively deep and caused searches to fail while compiling the query.
    normalized_column = func.translate(func.lower(column), _ACCENT_SOURCE, _ACCENT_TARGET)
    return normalized_column.like(f"%{normalize_search_text(value)}%")

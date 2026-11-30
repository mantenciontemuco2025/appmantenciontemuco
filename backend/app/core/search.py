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


def normalize_search_text(value: str) -> str:
    decomposed = unicodedata.normalize("NFD", value).casefold()
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def accent_insensitive_contains(column: ColumnElement, value: str) -> ColumnElement:
    """Build a portable SQL expression matching text regardless of accents."""
    normalized_column = func.lower(column)
    for base, accented_chars in _ACCENT_GROUPS.items():
        for accented in accented_chars:
            normalized_column = func.replace(normalized_column, accented, base)
    return normalized_column.like(f"%{normalize_search_text(value)}%")

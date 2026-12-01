"""Normalización de texto: Unicode, guiones, espacios y claves de encabezado."""

import re
import unicodedata
from difflib import SequenceMatcher

# Guiones Unicode equivalentes a "-" (además de los que NFKC ya convierte).
_DASHES = "‐‑‒–—―−﹘﹣－"
_DASH_TABLE = str.maketrans(dict.fromkeys(_DASHES, "-"))
_WHITESPACE = re.compile(r"\s+")
_LEADING_NUMBERING = re.compile(r"^\s*\d+(?:\.\d+)*\.?\s+")
_TRAILING_PUNCTUATION = re.compile(r"[\s:.;,\-]+$")


def normalize_text(text: str) -> str:
    """NFKC, guiones unificados y espacios colapsados (NBSP, tabulaciones, saltos)."""
    text = unicodedata.normalize("NFKC", text).translate(_DASH_TABLE)
    return _WHITESPACE.sub(" ", text).strip()


def strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def heading_key(text: str) -> str:
    """Clave comparable de un encabezado: ``"4  Referencias:"`` -> ``"referencias"``."""
    text = _LEADING_NUMBERING.sub("", normalize_text(text))
    text = _TRAILING_PUNCTUATION.sub("", text)
    return strip_accents(text).casefold()


_NON_ALNUM = re.compile(r"[^0-9a-z]+")
_PARENTHESIZED = re.compile(r"\([^)]*\)")


_ALNUM = frozenset("0123456789abcdefghijklmnopqrstuvwxyz")


def fold_char(ch: str) -> str:
    """Un carácter en su forma comparable: sin tildes, en minúsculas; lo demás, espacio."""
    folded = strip_accents(ch).casefold()
    return folded if folded and all(c in _ALNUM for c in folded) else " "


def fold_text(text: str) -> tuple[str, list[int]]:
    """Texto comparable (sin tildes ni mayúsculas; puntuación como un espacio) con el mapa de
    posiciones: ``mapping[i]`` es la posición en ``text`` del carácter ``i`` del resultado."""
    out: list[str] = []
    mapping: list[int] = []
    for index, ch in enumerate(text):
        for folded in fold_char(ch):
            if folded == " " and (not out or out[-1] == " "):
                continue
            out.append(folded)
            mapping.append(index)
    if out and out[-1] == " ":
        out.pop()
        mapping.pop()
    return "".join(out), mapping


def fold_phrase(text: str) -> str:
    """Forma comparable de un título, alias o frase: ``"Política (SGC)."`` -> ``"politica sgc"``."""
    return _NON_ALNUM.sub(" ", strip_accents(normalize_text(text)).casefold()).strip()


def comparable_titles(title: str) -> set[str]:
    """Variantes sin tildes ni mayúsculas: sin el texto entre paréntesis y sin los paréntesis.

    "(Procedimiento de) Compras" se compara como "compras" y como "procedimiento de compras".
    """

    def clean(text: str) -> str:
        return strip_accents(normalize_text(text)).casefold().strip()

    return {clean(_PARENTHESIZED.sub(" ", title)), clean(title.replace("(", " ").replace(")", " "))}


def similar_titles(a: str, b: str, threshold: float = 0.8) -> bool:
    """Un título contiene al otro o se parecen al menos ``threshold`` (SequenceMatcher)."""
    for left in comparable_titles(a):
        for right in comparable_titles(b):
            if left and right and (left in right or right in left):
                return True
            if SequenceMatcher(None, left, right).ratio() >= threshold:
                return True
    return False

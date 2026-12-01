"""Parámetros de la sección REFERENCIAS y de la búsqueda textual, ampliables con un TOML."""

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from app.ingestion.normalize import fold_phrase, heading_key

DEFAULT_GROUP = "general"


@dataclass(frozen=True, slots=True)
class ExtractionConfig:
    # Claves de encabezado (ver normalize.heading_key) que abren la sección.
    section_aliases: frozenset[str] = frozenset({"referencias"})
    # Encabezados que cierran la sección aunque no tengan numeración ni nivel conocido.
    terminators: frozenset[str] = frozenset(
        {
            "historial",
            "control de cambios",
            "definiciones",
            "descripcion",
            "anexos",
            "anexo",
            "aprobaciones",
            "registros",
            "desarrollo",
            "objetivo",
            "alcance",
            "responsabilidades",
        }
    )
    # Subtítulos que cambian el grupo de aparición sin cerrar la sección.
    subgroups: dict[str, str] = field(default_factory=lambda: {"procedimientos": "procedimientos"})
    # Encabezados que abren una tabla de contenido.
    toc_titles: frozenset[str] = frozenset(
        {"tabla de contenido", "tabla de contenidos", "indice", "contenido"}
    )


def load_extraction_config(path: Path | None) -> ExtractionConfig:
    """Combina los valores por defecto con ``[referencias]`` de un archivo TOML.

    Ejemplo::

        [referencias]
        section_aliases = ["referencias", "documentos de referencia"]
        terminators = ["historial", "anexos"]
        subgroups = { "procedimientos" = "procedimientos", "registros" = "registros" }
    """
    default = ExtractionConfig()
    if path is None:
        return default
    with path.open("rb") as handle:
        data = tomllib.load(handle).get("referencias", {})

    def keys(name: str, fallback: frozenset[str]) -> frozenset[str]:
        values = data.get(name)
        return frozenset(heading_key(v) for v in values) if values is not None else fallback

    subgroups = data.get("subgroups")
    return ExtractionConfig(
        section_aliases=keys("section_aliases", default.section_aliases),
        terminators=keys("terminators", default.terminators),
        subgroups=(
            {heading_key(k): v for k, v in subgroups.items()}
            if subgroups is not None
            else default.subgroups
        ),
        toc_titles=keys("toc_titles", default.toc_titles),
    )


DEFAULT_TRIGGER_PHRASES = (
    "ver",
    "vease",
    "segun",
    "conforme a",
    "de acuerdo con",
    "de acuerdo a",
    "establecido en",
    "indicado en",
    "descrito en",
    "definido en",
    "referirse a",
    "remitirse a",
    "modificar",
    "actualizar",
    "revisar",
)


@dataclass(frozen=True, slots=True)
class TextualConfig:
    """Búsqueda de referencias textuales (menciones en el cuerpo del documento).

    Se combina con ``[textual]`` del mismo TOML de ``ISO_EXTRACTION_CONFIG``::

        [textual]
        trigger_phrases = ["ver", "según", "conforme a", "modificar"]
        trigger_window = 8          # palabras antes de la mención
        min_name_words = 3          # un nombre más corto no se busca (salvo alias)
        min_name_chars = 15
        fuzzy_min_words = 4         # títulos aproximados: solo nombres de 4+ palabras
        fuzzy_threshold = 0.85
        fuzzy_token_overlap = 0.6
    """

    # Frases que, antes de una mención, suben su confianza (sin tildes, en minúsculas).
    trigger_phrases: tuple[str, ...] = DEFAULT_TRIGGER_PHRASES
    trigger_window: int = 8
    min_name_words: int = 3
    min_name_chars: int = 15
    fuzzy_min_words: int = 4
    fuzzy_threshold: float = 0.85
    fuzzy_token_overlap: float = 0.6


def load_textual_config(path: Path | None) -> TextualConfig:
    default = TextualConfig()
    if path is None:
        return default
    with path.open("rb") as handle:
        data = tomllib.load(handle).get("textual", {})
    triggers = data.get("trigger_phrases")
    return TextualConfig(
        trigger_phrases=(
            tuple(fold_phrase(t) for t in triggers if fold_phrase(t))
            if triggers is not None
            else default.trigger_phrases
        ),
        trigger_window=int(data.get("trigger_window", default.trigger_window)),
        min_name_words=int(data.get("min_name_words", default.min_name_words)),
        min_name_chars=int(data.get("min_name_chars", default.min_name_chars)),
        fuzzy_min_words=int(data.get("fuzzy_min_words", default.fuzzy_min_words)),
        fuzzy_threshold=float(data.get("fuzzy_threshold", default.fuzzy_threshold)),
        fuzzy_token_overlap=float(data.get("fuzzy_token_overlap", default.fuzzy_token_overlap)),
    )

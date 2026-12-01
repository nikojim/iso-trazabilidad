"""Catálogo de documentos por norma: un CSV editable por norma en ``ISO_CATALOG_DIR``.

Formato (UTF-8 con BOM y ``;``, se abre en Excel)::

    codigo;nombre;alias;ultimo_procesamiento;estado
    PR-SGG-000;Control de Documentos y Registros;CDR|Control documental;2026-11-30 14:02;activo

- ``alias``: nombres alternativos separados por ``|`` (las siglas se buscan respetando
  mayúsculas).
- ``estado``: ``activo``, ``baja`` (el documento ya no está en el corpus) o ``manual`` (fila
  agregada a mano: se busca en el texto aunque no haya documento).
- Se aceptan archivos de 3 columnas escritos a mano (``codigo;nombre;ultimo_procesamiento``).

Al regenerar **gana el archivo**: se conservan el nombre y los alias editados y las filas
manuales; se agregan los documentos nuevos y se actualizan la fecha y el estado.

``exclusiones.txt`` (misma carpeta) lista, una por línea, frases genéricas que no se buscan
en el texto aunque sean el nombre o alias de un documento.
"""

import csv
import hashlib
import io
import json
import os
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ingestion.codes import CODE_PATTERN
from app.ingestion.config import TextualConfig
from app.ingestion.normalize import fold_phrase
from app.ingestion.textual import CatalogRow
from app.models import Document

COLUMNS = ("codigo", "nombre", "alias", "ultimo_procesamiento", "estado")
LEGACY_COLUMNS = ("codigo", "nombre", "ultimo_procesamiento")
EXCLUSIONS_FILE = "exclusiones.txt"
ALIAS_SEPARATOR = "|"
DATE_FORMAT = "%Y-%m-%d %H:%M"
_ENCODINGS = ("utf-8-sig", "cp1252")
_EXCLUSIONS_TEMPLATE = (
    "# Frases que no se buscan en el texto aunque sean el nombre o alias de un documento.\n"
    "# Una por línea; las líneas con # se ignoran. Ejemplos:\n"
    "# Política\n"
    "# Procedimiento\n"
)


class EntryState(StrEnum):
    ACTIVE = "activo"
    RETIRED = "baja"
    MANUAL = "manual"


@dataclass(slots=True)
class CatalogEntry:
    code: str
    name: str
    aliases: tuple[str, ...] = ()
    last_processed: str = ""
    state: EntryState = EntryState.ACTIVE


@dataclass(slots=True)
class NormaCatalog:
    norma: str
    entries: dict[str, CatalogEntry] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)  # filas ignoradas al leer


@dataclass(slots=True)
class CatalogChanges:
    norma: str
    path: Path
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    retired: list[str] = field(default_factory=list)
    manual: int = 0
    total: int = 0
    # Código -> (nombre del catálogo, título en la base): editados a mano o desactualizados.
    name_differs: dict[str, tuple[str, str]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    written: bool = False


# ----------------------------------------------------------------------------- rutas


def catalog_path(catalog_dir: Path, norma: str) -> Path:
    """``data/catalog/<norma>.csv``. La norma es un nombre de carpeta: no lleva separadores."""
    if not norma or any(sep in norma for sep in ("/", "\\")) or norma in (".", ".."):
        raise ValueError(f"Nombre de norma inválido para el catálogo: {norma!r}")
    return catalog_dir / f"{norma}.csv"


def catalog_files(catalog_dir: Path) -> dict[str, Path]:
    if not catalog_dir.is_dir():
        return {}
    return {path.stem: path for path in sorted(catalog_dir.glob("*.csv")) if path.is_file()}


# ----------------------------------------------------------------------------- lectura


def read_catalog(path: Path, norma: str | None = None) -> NormaCatalog:
    catalog = NormaCatalog(norma or path.stem)
    if not path.is_file():
        return catalog
    rows = list(csv.reader(io.StringIO(_read_text(path)), delimiter=_delimiter(path)))
    columns: tuple[str, ...] | None = None
    for line_number, row in enumerate(rows, start=1):
        cells = [cell.strip() for cell in row]
        if not any(cells) or cells[0].startswith("#"):
            continue
        if columns is None:
            header = tuple(fold_phrase(cell).replace(" ", "_") for cell in cells)
            if header and header[0] == "codigo":
                columns = header
                continue
            columns = COLUMNS if len(cells) > len(LEGACY_COLUMNS) else LEGACY_COLUMNS
        entry, problem = _entry(dict(zip(columns, cells, strict=False)), line_number)
        if problem:
            catalog.problems.append(problem)
            continue
        assert entry is not None
        if entry.code in catalog.entries:
            catalog.problems.append(f"línea {line_number}: {entry.code} repetido; se ignora")
            continue
        catalog.entries[entry.code] = entry
    return catalog


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    for encoding in _ENCODINGS:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _delimiter(path: Path) -> str:
    first = next((line for line in _read_text(path).splitlines() if line.strip()), "")
    for delimiter in (";", "\t", ","):
        if delimiter in first:
            return delimiter
    return ";"


def _entry(values: dict[str, str], line_number: int) -> tuple[CatalogEntry | None, str | None]:
    code = values.get("codigo", "").strip().upper().strip("[]").strip()
    if not CODE_PATTERN.match(code):
        return None, f"línea {line_number}: código inválido {values.get('codigo', '')!r}"
    aliases = tuple(
        alias.strip() for alias in values.get("alias", "").split(ALIAS_SEPARATOR) if alias.strip()
    )
    raw_state = fold_phrase(values.get("estado", ""))
    try:
        state = EntryState(raw_state) if raw_state else EntryState.ACTIVE
    except ValueError:
        return None, f"línea {line_number}: estado desconocido {values.get('estado')!r}"
    return (
        CatalogEntry(
            code=code,
            name=values.get("nombre", "").strip(),
            aliases=aliases,
            last_processed=values.get("ultimo_procesamiento", "").strip(),
            state=state,
        ),
        None,
    )


def read_exclusions(catalog_dir: Path) -> list[str]:
    path = catalog_dir / EXCLUSIONS_FILE
    if not path.is_file():
        return []
    return [
        line.strip()
        for line in _read_text(path).splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


# ----------------------------------------------------------------------------- regeneración


def merge(
    catalog: NormaCatalog, documents: Iterable[Document], path: Path
) -> tuple[NormaCatalog, CatalogChanges]:
    """Combina el archivo con la base; **gana el archivo** en nombre y alias."""
    changes = CatalogChanges(catalog.norma, path, problems=list(catalog.problems))
    merged = NormaCatalog(catalog.norma)
    seen: set[str] = set()
    for document in sorted(documents, key=lambda d: d.code):
        seen.add(document.code)
        state = EntryState.ACTIVE if document.is_active else EntryState.RETIRED
        processed = _format_date(document.last_processed_at)
        existing = catalog.entries.get(document.code)
        if existing is None:
            if not document.is_active:
                continue  # un documento dado de baja que nunca estuvo en el catálogo
            merged.entries[document.code] = CatalogEntry(
                document.code, document.title or document.code, (), processed, state
            )
            changes.added.append(document.code)
            continue
        name = existing.name or document.title or document.code
        if document.title and fold_phrase(name) != fold_phrase(document.title):
            changes.name_differs[document.code] = (name, document.title)
        if state is EntryState.RETIRED and existing.state is not EntryState.RETIRED:
            changes.retired.append(document.code)
        elif (processed, state) != (existing.last_processed, existing.state):
            changes.updated.append(document.code)
        merged.entries[document.code] = CatalogEntry(
            document.code, name, existing.aliases, processed, state
        )
    for code, entry in catalog.entries.items():
        if code in seen:
            continue
        if entry.state is EntryState.ACTIVE:
            # Estaba en la base y se purgó: queda como baja, nunca se borra la fila.
            entry = CatalogEntry(
                code, entry.name, entry.aliases, entry.last_processed, EntryState.RETIRED
            )
            changes.retired.append(code)
        merged.entries[code] = entry
    merged.entries = dict(sorted(merged.entries.items()))
    changes.manual = sum(1 for e in merged.entries.values() if e.state is EntryState.MANUAL)
    changes.total = len(merged.entries)
    return merged, changes


def write_catalog(path: Path, catalog: NormaCatalog) -> None:
    """Escritura atómica (archivo temporal + reemplazo): un corte nunca deja el CSV a medias."""
    path.parent.mkdir(parents=True, exist_ok=True)
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(COLUMNS)
    for entry in catalog.entries.values():
        writer.writerow(
            [
                entry.code,
                entry.name,
                ALIAS_SEPARATOR.join(entry.aliases),
                entry.last_processed,
                entry.state.value,
            ]
        )
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".catalogo-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8-sig", newline="") as stream:
            stream.write(buffer.getvalue())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def build_catalogs(
    session: Session,
    catalog_dir: Path,
    normas: Iterable[str] | None = None,
    *,
    write: bool = True,
) -> list[CatalogChanges]:
    """Regenera el catálogo de cada norma (todas las de la base si no se indican)."""
    query = select(Document).where(Document.norma != "")
    wanted = sorted(set(normas)) if normas is not None else None
    if wanted is not None:
        query = query.where(Document.norma.in_(wanted))
    by_norma: dict[str, list[Document]] = {}
    for document in session.scalars(query):
        by_norma.setdefault(document.norma, []).append(document)
    names = (
        wanted if wanted is not None else sorted(set(by_norma) | set(catalog_files(catalog_dir)))
    )
    results = []
    for norma in names:
        path = catalog_path(catalog_dir, norma)
        merged, changes = merge(read_catalog(path, norma), by_norma.get(norma, []), path)
        if write:
            write_catalog(path, merged)
            changes.written = True
        results.append(changes)
    if write:
        _ensure_exclusions_file(catalog_dir)
    return results


def _ensure_exclusions_file(catalog_dir: Path) -> None:
    path = catalog_dir / EXCLUSIONS_FILE
    if not path.exists():
        path.write_text(_EXCLUSIONS_TEMPLATE, encoding="utf-8")


def _format_date(value: datetime | None) -> str:
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)  # SQLite devuelve fechas sin zona, escritas en UTC
    return value.astimezone().strftime(DATE_FORMAT)


# ----------------------------------------------------------------------------- búsqueda


@dataclass(slots=True)
class LoadedCatalog:
    """Catálogo listo para la búsqueda textual, con su huella."""

    rows: list[CatalogRow]
    exclusions: list[str]
    fingerprint: str


def load_catalog(
    catalog_dir: Path, config: TextualConfig, extraction_fingerprint: str
) -> LoadedCatalog:
    """Filas activas y manuales de todas las normas.

    La huella cubre lo que cambia el resultado de la búsqueda (códigos, nombres, alias,
    estados, exclusiones, configuración y reglas del extractor) y **no** las fechas: así
    regenerar el catálogo sin cambios no obliga a re-escanear todo.
    """
    rows: list[CatalogRow] = []
    for norma, path in catalog_files(catalog_dir).items():
        for entry in read_catalog(path, norma).entries.values():
            if entry.state is EntryState.RETIRED:
                continue
            rows.append(CatalogRow(norma, entry.code, entry.name or None, entry.aliases))
    exclusions = read_exclusions(catalog_dir)
    digest = hashlib.sha256()
    digest.update(
        json.dumps(
            {
                "rows": sorted([r.norma, r.code, r.name or "", list(r.aliases)] for r in rows),
                "exclusions": sorted(fold_phrase(e) for e in exclusions),
                "config": [
                    list(config.trigger_phrases),
                    config.trigger_window,
                    config.min_name_words,
                    config.min_name_chars,
                    config.fuzzy_min_words,
                    config.fuzzy_threshold,
                    config.fuzzy_token_overlap,
                ],
                "extractor": extraction_fingerprint,
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode()
    )
    return LoadedCatalog(rows, exclusions, digest.hexdigest())

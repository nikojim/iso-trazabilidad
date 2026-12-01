"""Validación del catálogo de una norma contra su lista maestra (p. ej. LC-SGSA-915).

La lista maestra es el documento oficial que enumera qué documentos existen y con qué
nombre. Se lee como **validación** (no aporta referencias al grafo): cada fila o línea que
empieza con un código válido es una entrada, con el resto de la fila como nombre (puede
incluir versión, fecha o responsable: la comparación de nombres tolera texto extra).

Resultados, guardados como incidencias de una corrida de validación:
- ``master_list_missing_document``: la lista lo nombra y no está en el corpus;
- ``master_list_unlisted_document``: está en el corpus y la lista no lo nombra;
- ``master_list_title_mismatch``: el nombre de la lista no se parece al del catálogo.
"""

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.ingestion.codes import CODE_PATTERN
from app.ingestion.normalize import normalize_text, similar_titles
from app.ingestion.readers import ReadError, detect_format, read_document
from app.ingestion.types import BlockKind, Issue
from app.models import Document, FileFormat, QualityIssue, Severity
from app.models.base import utcnow
from app.services.catalog_file import EntryState, catalog_path, read_catalog
from app.services.sync import MASTER_LIST_ISSUE_TYPES

_LEADING_CODE = re.compile(
    r"^\s*\[?\s*([A-Z]{2,4}-[A-Z0-9]{2,5}-\d{3,5})(?:-\d{1,3})?\s*\]?(?![\w])", re.IGNORECASE
)
_SEPARATORS = " -:–|;\t"


class MasterListError(ValueError):
    """La lista maestra no se puede ubicar o leer."""


@dataclass(frozen=True, slots=True)
class MasterEntry:
    code: str
    text: str  # resto de la fila: nombre (y quizás versión, fecha…)
    page: int | None = None


@dataclass(slots=True)
class MasterListResult:
    norma: str
    source: str  # ruta del archivo de la lista
    list_code: str | None
    entries: int = 0
    missing: list[MasterEntry] = field(default_factory=list)
    unlisted: list[tuple[str, str]] = field(default_factory=list)  # (código, nombre del catálogo)
    mismatched: list[tuple[str, str, str]] = field(
        default_factory=list
    )  # (código, lista, catálogo)

    @property
    def ok(self) -> bool:
        return not (self.missing or self.unlisted or self.mismatched)

    def issues(self) -> list[Issue]:
        issues = [
            Issue(
                "master_list_missing_document",
                Severity.WARNING,
                f"La lista maestra de {self.norma} nombra {e.code} ({e.text or 'sin nombre'}), "
                "que no está en el corpus",
                {"norma": self.norma, "code": e.code, "list_text": e.text, "page": e.page},
            )
            for e in self.missing
        ]
        issues += [
            Issue(
                "master_list_unlisted_document",
                Severity.WARNING,
                f"{code} ({name}) está en {self.norma} pero no figura en la lista maestra",
                {"norma": self.norma, "code": code, "name": name},
            )
            for code, name in self.unlisted
        ]
        issues += [
            Issue(
                "master_list_title_mismatch",
                Severity.INFO,
                f"{code}: la lista maestra dice {listed!r} y el catálogo {name!r}",
                {"norma": self.norma, "code": code, "list_text": listed, "name": name},
            )
            for code, listed, name in self.mismatched
        ]
        return issues


# ----------------------------------------------------------------------------- lectura


def read_master_list(path: Path) -> list[MasterEntry]:
    """Entradas (código + resto de la fila) de un PDF, DOCX o planilla XLSX/XLSM."""
    file_format = detect_format(path)
    if file_format in (FileFormat.XLSX, FileFormat.XLSM):
        return _from_workbook(path)
    if file_format is FileFormat.XLS:
        raise MasterListError(
            "Una lista maestra en XLS binario no se puede leer: guardarla como XLSX"
        )
    try:
        content = read_document(path)
    except ReadError as exc:
        raise MasterListError(str(exc)) from exc
    rows: dict[tuple[object, ...], list[tuple[str, int | None]]] = {}
    order: list[tuple[object, ...]] = []
    for position, block in enumerate(content.blocks):
        if block.is_furniture:
            continue
        key: tuple[object, ...] = (
            ("row", block.table_index, block.row_index)
            if block.kind is BlockKind.CELL
            else ("line", position)
        )
        if key not in rows:
            rows[key] = []
            order.append(key)
        rows[key].append((block.text, block.page))
    entries = []
    for key in order:
        cells = rows[key]
        entry = _entry([text for text, _ in cells], cells[0][1])
        if entry is not None:
            entries.append(entry)
    return _unique(entries)


def _from_workbook(path: Path) -> list[MasterEntry]:
    try:
        workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    except (InvalidFileException, zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        raise MasterListError(f"No se pudo abrir la planilla: {exc}") from exc
    entries = []
    try:
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows(values_only=True):
                cells = [normalize_text(str(v)) for v in row if v is not None and str(v).strip()]
                entry = _entry(cells, None)
                if entry is not None:
                    entries.append(entry)
    finally:
        workbook.close()
    return _unique(entries)


def _entry(cells: list[str], page: int | None) -> MasterEntry | None:
    """La primera celda (o el comienzo de la línea) con un código válido abre una entrada."""
    for index, cell in enumerate(cells):
        match = _LEADING_CODE.match(cell)
        if match is None:
            continue
        code = match.group(1).upper()
        if not CODE_PATTERN.match(code):
            return None
        rest = [cell[match.end() :].strip(_SEPARATORS), *cells[index + 1 :]]
        text = " ".join(part for part in rest if part).strip(_SEPARATORS)
        return MasterEntry(code, text, page)
    return None


def _unique(entries: list[MasterEntry]) -> list[MasterEntry]:
    seen: set[str] = set()
    unique = []
    for entry in entries:
        if entry.code not in seen:
            seen.add(entry.code)
            unique.append(entry)
    return unique


# ----------------------------------------------------------------------------- validación


def locate_master_list(
    session: Session, documents_dir: Path, code: str, norma: str | None
) -> tuple[Path, str]:
    """Archivo del documento ``code`` (la lista maestra) y la norma que valida."""
    query = select(Document).where(Document.code == code.upper(), Document.is_active.is_(True))
    if norma:
        query = query.where(Document.norma == norma)
    documents = session.scalars(query).all()
    if not documents:
        where = f" en la norma {norma}" if norma else ""
        raise MasterListError(f"No hay un documento activo {code.upper()}{where}")
    if len(documents) > 1:
        normas = ", ".join(sorted(d.norma for d in documents))
        raise MasterListError(f"{code.upper()} está en varias normas ({normas}): indicar --norma")
    document = documents[0]
    return documents_dir / document.file_path, document.norma


def validate_master_list(
    entries: list[MasterEntry],
    catalog_dir: Path,
    norma: str,
    *,
    source: str,
    list_code: str | None = None,
) -> MasterListResult:
    """Compara la lista con el catálogo de la norma (filas activas y manuales)."""
    catalog = read_catalog(catalog_path(catalog_dir, norma), norma)
    current = {
        code: entry
        for code, entry in catalog.entries.items()
        if entry.state is not EntryState.RETIRED
    }
    listed = {entry.code: entry for entry in entries}
    result = MasterListResult(norma, source, list_code, entries=len(entries))
    for entry in entries:
        known = current.get(entry.code)
        if known is None:
            result.missing.append(entry)
        elif entry.text and known.name and not similar_titles(entry.text, known.name):
            result.mismatched.append((entry.code, entry.text, known.name))
    for code, entry in current.items():
        if code not in listed and code != list_code:
            result.unlisted.append((code, entry.name))
    return result


def store_issues(session: Session, result: MasterListResult, run_id: int | None) -> int:
    """Cierra las incidencias de la validación anterior de esa lista y guarda las nuevas."""
    session.execute(
        update(QualityIssue)
        .where(
            QualityIssue.issue_type.in_(list(MASTER_LIST_ISSUE_TYPES)),
            QualityIssue.file_path == result.source,
            QualityIssue.resolved_at.is_(None),
        )
        .values(resolved_at=utcnow())
    )
    documents = {
        d.code: d.id
        for d in session.scalars(select(Document).where(Document.norma == result.norma))
    }
    issues = result.issues()
    for issue in issues:
        code = issue.details.get("code")
        session.add(
            QualityIssue(
                run_id=run_id,
                document_id=documents.get(code) if code else None,
                file_path=result.source,
                code=code,
                issue_type=issue.type,
                severity=issue.severity,
                message=issue.message,
                details_json=issue.details,
            )
        )
    return len(issues)

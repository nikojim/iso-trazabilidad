"""Escaneo de referencias textuales: cada documento contra el catálogo de todas las normas.

Se corre al final de cada ingesta (después de regenerar el catálogo) y con
``iso-trace escanear-textuales``. Un documento se vuelve a escanear si cambió su archivo
(``sha256``) o la huella del catálogo y de las reglas (``textual_fingerprint``): editar un
nombre, un alias o las exclusiones, o incorporar un documento nuevo, re-escanea todo.

Cada documento se escribe en **su propia transacción**: una falla de lectura conserva sus
referencias textuales vigentes (CLAUDE.md, reglas 6 y 8).
"""

import logging
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.db.meta import bump_graph_version
from app.db.session import session_scope
from app.ingestion.config import ExtractionConfig, TextualConfig
from app.ingestion.readers import ReadError
from app.ingestion.textual import (
    CatalogIndex,
    SourceInfo,
    TextualResult,
    find_textual_references,
    read_body,
)
from app.ingestion.types import Issue
from app.models import Document, Severity
from app.models.base import utcnow
from app.models.enums import SPREADSHEET_FORMATS
from app.services import sync
from app.services.catalog_file import LoadedCatalog, load_catalog
from app.services.graph import norma_names
from app.services.run_log import RunLogger
from app.services.scanner import resolve_within

_SKIP_REASONS = {
    "requiere_ocr": "El PDF requiere OCR: no se buscaron referencias textuales",
    "seccion_ambigua": (
        "La sección REFERENCIAS es ambigua: no se puede separar del cuerpo; se conservan las "
        "referencias textuales vigentes"
    ),
}


@dataclass(slots=True)
class TextualDocumentReport:
    label: str  # "norma/código"
    action: str  # scanned, skipped, error
    references: int = 0
    occurrences: int = 0
    externals: int = 0
    changed: bool = False
    message: str | None = None


@dataclass(slots=True)
class TextualScanReport:
    fingerprint: str
    documents: list[TextualDocumentReport] = field(default_factory=list)
    up_to_date: int = 0

    def count(self, action: str) -> int:
        return sum(1 for d in self.documents if d.action == action)

    @property
    def references_count(self) -> int:
        return sum(d.references for d in self.documents)

    @property
    def occurrences_count(self) -> int:
        return sum(d.occurrences for d in self.documents)

    @property
    def externals_count(self) -> int:
        return sum(d.externals for d in self.documents)


@dataclass(frozen=True, slots=True)
class _Target:
    id: int
    norma: str
    code: str
    title: str | None
    path: str
    sha256: str


class TextualScanService:
    def __init__(
        self,
        engine: Engine,
        documents_dir: Path,
        catalog_dir: Path,
        extraction_config: ExtractionConfig,
        textual_config: TextualConfig,
        extraction_fingerprint: str,
    ) -> None:
        self.engine = engine
        self.root = documents_dir.resolve()
        self.catalog_dir = catalog_dir
        self.extraction_config = extraction_config
        self.textual_config = textual_config
        self.extraction_fingerprint = extraction_fingerprint

    def load(self) -> LoadedCatalog:
        return load_catalog(self.catalog_dir, self.textual_config, self.extraction_fingerprint)

    def scan(self, *, run_id: int | None, log: RunLogger, force: bool = False) -> TextualScanReport:
        catalog = self.load()
        index = CatalogIndex.from_rows(catalog.rows, catalog.exclusions, self.textual_config)
        report = TextualScanReport(catalog.fingerprint)
        log.info(
            "textual_inicio",
            catalogo=len(catalog.rows),
            exclusiones=len(catalog.exclusions),
            huella=catalog.fingerprint[:12],
            forzado=force or None,
        )
        for issue in index.issues:
            log.info(issue.type, mensaje=issue.message, **issue.details)
        with session_scope(self.engine) as session:
            normas = norma_names(session)
            targets, up_to_date = self._targets(session, catalog.fingerprint, force)
        report.up_to_date = up_to_date
        for target in targets:
            report.documents.append(
                self._scan_one(target, index, catalog.fingerprint, normas, run_id, log)
            )
        log.info(
            "textual_resumen",
            escaneados=report.count("scanned"),
            sin_cambios=report.up_to_date,
            omitidos=report.count("skipped"),
            errores=report.count("error"),
            referencias=report.references_count,
            ocurrencias=report.occurrences_count,
            externas=report.externals_count,
        )
        return report

    def _targets(
        self, session: Session, fingerprint: str, force: bool
    ) -> tuple[list[_Target], int]:
        documents = session.scalars(
            select(Document)
            .where(Document.is_active.is_(True), Document.norma != "")
            .order_by(Document.norma, Document.code)
        ).all()
        targets = []
        up_to_date = 0
        for document in documents:
            if document.file_format in SPREADSHEET_FORMATS:
                continue  # las planillas no se analizan (CLAUDE.md, regla 13)
            if (
                not force
                and document.textual_fingerprint == fingerprint
                and document.textual_sha256 == document.sha256
            ):
                up_to_date += 1
                continue
            targets.append(
                _Target(
                    document.id,
                    document.norma,
                    document.code,
                    document.title,
                    document.file_path,
                    document.sha256,
                )
            )
        return targets, up_to_date

    def _scan_one(
        self,
        target: _Target,
        index: CatalogIndex,
        fingerprint: str,
        normas: list[str],
        run_id: int | None,
        log: RunLogger,
    ) -> TextualDocumentReport:
        label = f"{target.norma}/{target.code}"
        try:
            path = resolve_within(self.root / target.path, self.root)
            body = read_body(path, self.extraction_config)
        except (ReadError, OSError, ValueError) as exc:
            message = f"No se pudo leer el archivo para buscar referencias textuales: {exc}"
            self._record(target, run_id, [Issue("textual_read_error", Severity.ERROR, message)])
            log.error("textual_error", documento=label, ruta=target.path, error=str(exc))
            return TextualDocumentReport(label, "error", message=message)
        except Exception as exc:  # un lector que falla no frena el resto del escaneo
            log.exception("textual_error", exc, documento=label, ruta=target.path)
            return TextualDocumentReport(label, "error", message=str(exc))

        if body.blocks is None:
            reason = body.skipped_reason or "omitido"
            issues = (
                [Issue("textual_scan_skipped", Severity.WARNING, _SKIP_REASONS[reason])]
                if reason in _SKIP_REASONS
                else []
            )
            self._record(target, run_id, issues, fingerprint=fingerprint)
            log.warning("textual_omitido", documento=label, motivo=reason)
            return TextualDocumentReport(label, "skipped", message=reason)

        result = find_textual_references(
            body.blocks,
            index,
            SourceInfo(target.norma, target.code, target.title),
            self.textual_config,
        )
        try:
            changed = self._write(target, result, fingerprint, normas, run_id)
        except Exception as exc:
            log.exception("textual_error", exc, documento=label, ruta=target.path)
            return TextualDocumentReport(label, "error", message=str(exc))
        _log_document(log, label, result, changed)
        return TextualDocumentReport(
            label,
            "scanned",
            references=len(result.hits),
            occurrences=result.occurrence_count,
            externals=len(result.externals),
            changed=changed,
        )

    def _write(
        self,
        target: _Target,
        result: TextualResult,
        fingerprint: str,
        normas: list[str],
        run_id: int | None,
    ) -> bool:
        with session_scope(self.engine) as session:
            document = session.get(Document, target.id)
            if document is None:
                return False
            stats = sync.replace_textual_references(session, document, result.hits)
            externals_changed = sync.replace_external_references(
                session, document, result.externals, normas
            )
            document.textual_fingerprint = fingerprint
            document.textual_sha256 = target.sha256
            document.textual_scanned_at = utcnow()
            _replace_issues(session, document, run_id, result.issues)
            changed = stats.changed or externals_changed
            if changed:
                bump_graph_version(session)
            return changed

    def _record(
        self,
        target: _Target,
        run_id: int | None,
        issues: list[Issue],
        *,
        fingerprint: str | None = None,
    ) -> None:
        """Renueva las incidencias textuales sin tocar las referencias vigentes."""
        with session_scope(self.engine) as session:
            document = session.get(Document, target.id)
            if document is None:
                return
            _replace_issues(session, document, run_id, issues)
            if fingerprint is not None:
                document.textual_fingerprint = fingerprint
                document.textual_sha256 = target.sha256
                document.textual_scanned_at = utcnow()


def _replace_issues(
    session: Session, document: Document, run_id: int | None, issues: list[Issue]
) -> None:
    sync.close_open_issues(
        session,
        document_id=document.id,
        file_path=document.file_path,
        only=sync.TEXTUAL_ISSUE_TYPES,
    )
    sync.record_issues(
        session,
        issues,
        run_id=run_id,
        document_id=document.id,
        file_path=document.file_path,
        code=document.code,
    )


def _log_document(log: RunLogger, label: str, result: TextualResult, changed: bool) -> None:
    kinds = Counter(o.matched_by.value for h in result.hits for o in h.occurrences)
    confidence = Counter(h.confidence.value for h in result.hits)
    log.info(
        "textual",
        documento=label,
        referencias=len(result.hits),
        ocurrencias=result.occurrence_count,
        por_codigo=kinds.get("codigo", 0) + kinds.get("codigo+nombre", 0) or None,
        por_nombre=kinds.get("nombre", 0) or None,
        por_alias=kinds.get("alias", 0) or None,
        aproximadas=kinds.get("nombre_aproximado", 0) or None,
        alta=confidence.get("alta") or None,
        media=confidence.get("media") or None,
        baja=confidence.get("baja") or None,
        externas=len(result.externals) or None,
        cambios=changed or None,
    )
    for hit in result.hits:
        pages = sorted({o.page_number for o in hit.occurrences if o.page_number is not None})
        log.log(
            logging.DEBUG,
            "textual_referencia",
            documento=label,
            destino=hit.code,
            confianza=hit.confidence.value,
            como=sorted({o.matched_by.value for o in hit.occurrences}),
            paginas=pages or None,
        )
    for issue in result.issues:
        log.warning(issue.type, documento=label, mensaje=issue.message)

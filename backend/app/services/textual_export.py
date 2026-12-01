"""Listado y CSV de las referencias textuales (menciones en el cuerpo), una fila por mención."""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased, selectinload

from app.models import Confidence, Document, DocumentReference, ReferenceOrigin
from app.services.impact import csv_text

TEXTUAL_CSV_COLUMNS = [
    "norma_origen",
    "origen",
    "titulo_origen",
    "pagina",
    "aprox",
    "seccion_origen",
    "norma_destino",
    "destino",
    "titulo_destino",
    "seccion_destino",
    "coincidencia",
    "confianza",
    "disparador",
    "resuelto",
    "declarado_en_referencias",
    "extracto",
]
LEGEND = (
    "Referencias textuales: menciones a otros documentos fuera de la sección REFERENCIAS. "
    "La página de un DOCX es aproximada."
)


@dataclass(frozen=True, slots=True)
class TextualRow:
    source_norma: str
    source_code: str
    source_title: str | None
    page: int | None
    page_estimated: bool
    section_heading: str | None
    target_norma: str | None
    target_code: str
    target_title: str | None
    target_section: str | None
    matched_by: str | None
    confidence: str | None
    trigger: str | None
    resolved: bool
    declared: bool
    excerpt: str | None


def confidences_at_least(minimum: Confidence) -> list[Confidence]:
    return [c for c in Confidence if c.rank >= minimum.rank]


def textual_rows(
    session: Session, norma: str | None = None, min_confidence: Confidence = Confidence.LOW
) -> list[TextualRow]:
    source, target = aliased(Document), aliased(Document)
    query = (
        select(DocumentReference, source, target)
        .join(source, DocumentReference.source_document_id == source.id)
        .outerjoin(target, DocumentReference.target_document_id == target.id)
        .where(
            DocumentReference.origin == ReferenceOrigin.TEXTUAL,
            DocumentReference.confidence.in_(confidences_at_least(min_confidence)),
            source.is_active.is_(True),
        )
        .options(selectinload(DocumentReference.occurrences))
        .order_by(source.norma, source.code, DocumentReference.target_code)
    )
    if norma:
        query = query.where(source.norma == norma)
    declared = set(
        session.execute(
            select(DocumentReference.source_document_id, DocumentReference.target_code).where(
                DocumentReference.origin == ReferenceOrigin.SECTION
            )
        ).all()
    )
    rows = []
    for reference, source_doc, target_doc in session.execute(query).all():
        for occurrence in reference.occurrences:
            rows.append(
                TextualRow(
                    source_norma=source_doc.norma,
                    source_code=source_doc.code,
                    source_title=source_doc.title,
                    page=occurrence.page_number,
                    page_estimated=occurrence.page_estimated,
                    section_heading=occurrence.section_heading,
                    target_norma=target_doc.norma if target_doc else None,
                    target_code=reference.target_code,
                    target_title=target_doc.title if target_doc else reference.target_title_hint,
                    target_section=occurrence.target_section,
                    matched_by=occurrence.matched_by,
                    confidence=occurrence.confidence.value if occurrence.confidence else None,
                    trigger=occurrence.trigger,
                    resolved=target_doc is not None,
                    declared=(source_doc.id, reference.target_code) in declared,
                    excerpt=occurrence.evidence_excerpt,
                )
            )
    return rows


def textual_to_csv(rows: list[TextualRow], generated_at: datetime | None = None) -> str:
    """CSV para Excel (UTF-8 con BOM, ``;``); la primera fila es la leyenda con la fecha."""
    generated = (generated_at or datetime.now(UTC)).strftime("%Y-%m-%d %H:%M")
    table: list[list[object]] = [[f"{LEGEND} Generado: {generated}"], TEXTUAL_CSV_COLUMNS]
    for row in rows:
        table.append(
            [
                row.source_norma,
                row.source_code,
                row.source_title or "",
                row.page if row.page is not None else "",
                "sí" if row.page_estimated else "",
                row.section_heading or "",
                row.target_norma or "",
                row.target_code,
                row.target_title or "",
                row.target_section or "",
                row.matched_by or "",
                row.confidence or "",
                row.trigger or "",
                "sí" if row.resolved else "no",
                "sí" if row.declared else "no",
                row.excerpt or "",
            ]
        )
    return csv_text(table)

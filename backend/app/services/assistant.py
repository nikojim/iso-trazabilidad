"""Consultas de ISO Trace para asistentes (tools MCP): respuestas compactas y sin errores.

Pensado para un LLM: pocos campos, nombres claros, extractos cortos y estados explícitos.
Un documento se pide por código, por nombre o por ambos; si la búsqueda no es única la
respuesta trae ``status="ambiguous"`` con los candidatos (el chatbot pregunta al usuario) y,
si no encuentra nada, ``status="not_found"`` con sugerencias. Nunca escribe en la base.

El identificador de un documento es ``norma/código`` (igual que los nodos del grafo); un
código citado sin documento se identifica solo por el código.
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.meta import get_graph_version
from app.ingestion.normalize import fold_phrase, similar_titles
from app.models import (
    Confidence,
    Document,
    DocumentReference,
    IngestionRun,
    ReferenceOrigin,
)
from app.schemas.documents import ReferenceItem
from app.services import catalog, queries
from app.services.catalog_file import EntryState, catalog_files, read_catalog
from app.services.graph import GraphCache, GraphFilters, list_normas, node_key
from app.services.impact import DISCLAIMER, check_depth, impacted_by

SCHEMA_VERSION = "1.0"
EXCERPT_MAX_CHARS = 200
MAX_CANDIDATES = 10
FUZZY_THRESHOLD = 0.8
REFERENCES_NOTICE = (
    "Relaciones extraídas de los documentos: «referencias» = declaradas en la sección "
    "REFERENCIAS; «texto» = mencionadas en el cuerpo. Quien cita a un documento es un posible "
    "documento a revisar si ese documento cambia (no implica necesidad confirmada)."
)

Status = Literal["found", "ambiguous", "not_found"]
OriginLabel = Literal["referencias", "texto"]
MatchLabel = Literal["codigo", "nombre", "alias", "parcial", "aproximado"]
_ORIGIN_LABEL: dict[str, OriginLabel] = {"section": "referencias", "textual": "texto"}


class AssistantInputError(ValueError):
    """Parámetros de una consulta inválidos (por ejemplo, ni código ni nombre)."""


# ----------------------------------------------------------------------------- modelos


class DocumentRef(BaseModel):
    id: str = Field(description="Identificador: norma/código (o el código si no tiene documento)")
    code: str
    norma: str | None = Field(description="Norma (carpeta raíz); None si solo está citado")
    title: str | None
    document_type: str
    resolved: bool = Field(description="False si el código está citado pero no hay documento")
    extraction_status: str | None = None


class Candidate(BaseModel):
    id: str
    code: str
    norma: str
    title: str | None
    match: MatchLabel = Field(description="Cómo coincidió con lo pedido")


class Relation(BaseModel):
    id: str
    code: str
    norma: str | None
    title: str | None
    document_type: str
    cross_norma: bool = Field(description="El otro documento está en otra norma")
    origin: OriginLabel = Field(description="referencias: sección REFERENCIAS; texto: mención")
    confidence: str | None = Field(description="Solo menciones en el texto: alta, media o baja")
    declared_in_section: bool | None = Field(
        description="Solo menciones en el texto: la misma relación también está en REFERENCIAS"
    )
    resolved: bool = Field(description="False si el código citado no tiene documento")
    candidate_normas: list[str] = Field(description="Normas posibles de un código ambiguo")
    pages: list[str] = Field(description="Páginas donde aparece; «(aprox.)» si es estimada")
    excerpt: str | None = None


class ReferencesSummary(BaseModel):
    total: int
    cross_norma: int
    by_norma: dict[str, int] = Field(description="Relaciones por norma del otro documento")
    by_origin: dict[str, int]


class ReferencesOutput(BaseModel):
    schema_version: str = SCHEMA_VERSION
    status: Status
    message: str
    direction: Literal["cita", "lo citan"]
    document: DocumentRef | None = None
    candidates: list[Candidate] = []
    relations: list[Relation] = []
    truncated: bool = False
    summary: ReferencesSummary | None = None
    notice: str = REFERENCES_NOTICE


class ImpactItem(BaseModel):
    id: str
    code: str
    norma: str | None
    title: str | None
    document_type: str
    depth: int
    relation: Literal["directo", "indirecto"]
    path: list[str] = Field(description="Códigos en el sentido «cita a», hasta el documento")
    cross_norma: bool
    via_textual: bool = Field(description="La ruta pasa por una mención en el texto")
    resolved: bool


class ImpactOutput(BaseModel):
    schema_version: str = SCHEMA_VERSION
    status: Status
    message: str
    document: DocumentRef | None = None
    candidates: list[Candidate] = []
    depth: int | None = None
    direct: list[ImpactItem] = []
    indirect: list[ImpactItem] = []
    truncated: bool = False
    by_norma: dict[str, int] = {}
    notice: str = DISCLAIMER


class RunInfo(BaseModel):
    id: int
    mode: str
    status: str
    started_at: datetime
    ended_at: datetime | None


class NormaInfo(BaseModel):
    name: str
    documents: int
    references: int
    cross_norma: int
    unresolved: int


class StatusOutput(BaseModel):
    schema_version: str = SCHEMA_VERSION
    graph_version: int
    documents: int
    textual_references: int
    normas: list[NormaInfo]
    last_run: RunInfo | None


@dataclass(frozen=True, slots=True)
class QueryOptions:
    origins: frozenset[ReferenceOrigin] | None = None
    min_confidence: Confidence = Confidence.MEDIUM
    cross_norma_only: bool = False
    include_excerpts: bool = True
    max_items: int = 50


# ----------------------------------------------------------------------------- resolución


@dataclass(slots=True)
class _Resolved:
    status: Status
    message: str
    document: DocumentRef | None = None
    candidates: list[Candidate] | None = None


def _ref(document: Document) -> DocumentRef:
    return DocumentRef(
        id=node_key(document.norma, document.code),
        code=document.code,
        norma=document.norma,
        title=document.title,
        document_type=document.document_type,
        resolved=True,
        extraction_status=document.extraction_status.value,
    )


def _candidate(document: Document, match: MatchLabel) -> Candidate:
    return Candidate(
        id=node_key(document.norma, document.code),
        code=document.code,
        norma=document.norma,
        title=document.title,
        match=match,
    )


def _active(session: Session, norma: str | None) -> list[Document]:
    query = select(Document).where(Document.is_active.is_(True), Document.norma != "")
    if norma:
        query = query.where(Document.norma == norma)
    return list(session.scalars(query.order_by(Document.norma, Document.code)))


def _catalog_names(catalog_dir: Path | None) -> dict[tuple[str, str], list[tuple[str, MatchLabel]]]:
    """(norma, código) -> nombres y alias del catálogo (filas no dadas de baja)."""
    names: dict[tuple[str, str], list[tuple[str, MatchLabel]]] = {}
    if catalog_dir is None:
        return names
    for norma, path in catalog_files(catalog_dir).items():
        for entry in read_catalog(path, norma).entries.values():
            if entry.state is EntryState.RETIRED:
                continue
            values: list[tuple[str, MatchLabel]] = [(entry.name, "nombre")] if entry.name else []
            values += [(alias, "alias") for alias in entry.aliases]
            names[(norma, entry.code)] = values
    return names


def _by_name(documents: list[Document], name: str, catalog_dir: Path | None) -> list[Candidate]:
    """Exacto (título, nombre o alias del catálogo) > parcial > aproximado."""
    wanted = fold_phrase(name)
    if not wanted:
        return []
    names = _catalog_names(catalog_dir)
    exact: list[Candidate] = []
    for document in documents:
        options: list[tuple[str, MatchLabel]] = [(document.title or "", "nombre")]
        options += names.get((document.norma, document.code), [])
        match = next((kind for text, kind in options if fold_phrase(text) == wanted), None)
        if match is not None:
            exact.append(_candidate(document, match))
    if exact:
        return exact
    partial = [
        _candidate(document, "parcial")
        for document in documents
        if wanted in fold_phrase(document.title or "")
        or any(
            wanted in fold_phrase(text)
            for text, _ in names.get((document.norma, document.code), [])
        )
    ]
    if partial:
        return partial
    return [
        _candidate(document, "aproximado")
        for document in documents
        if document.title and similar_titles(name, document.title, FUZZY_THRESHOLD)
    ]


def _closest_by_title(documents: list[Document], name: str) -> list[Document]:
    """El título igual al nombre o, si no hay, el más parecido (empates: todos)."""
    wanted = fold_phrase(name)
    exact = [d for d in documents if fold_phrase(d.title or "") == wanted]
    if exact:
        return exact
    scores = {
        id(d): SequenceMatcher(None, wanted, fold_phrase(d.title or "")).ratio() for d in documents
    }
    best = max(scores.values(), default=0.0)
    if best < FUZZY_THRESHOLD:
        return documents
    return [d for d in documents if scores[id(d)] == best]


def resolve_document(
    session: Session,
    *,
    code: str | None,
    name: str | None,
    norma: str | None,
    catalog_dir: Path | None = None,
) -> _Resolved:
    code = catalog.normalize_code(code) if code and code.strip() else None
    name = name.strip() if name and name.strip() else None
    norma = norma.strip() if norma and norma.strip() else None
    if code is None and name is None:
        raise AssistantInputError("Indicar el código del documento, su nombre o ambos")
    documents = _active(session, norma)

    if code is not None:
        by_code = [d for d in documents if d.code == code]
        if len(by_code) > 1 and name:
            # El nombre desempata entre normas: «Manual de Gestión» de A o de B.
            by_code = _closest_by_title(by_code, name)
        if len(by_code) == 1:
            return _Resolved(
                "found", f"Documento {code} de la norma {by_code[0].norma}", _ref(by_code[0])
            )
        if by_code:
            return _Resolved(
                "ambiguous",
                f"{code} es un documento en varias normas; indicar la norma",
                candidates=[_candidate(d, "codigo") for d in by_code],
            )
        if norma is None and queries.is_cited(session, code):
            document_type = code.split("-")[0]
            return _Resolved(
                "found",
                f"{code} está citado pero no hay un documento con ese código",
                DocumentRef(
                    id=code,
                    code=code,
                    norma=None,
                    title=None,
                    document_type=document_type,
                    resolved=False,
                ),
            )
        if name is None:
            similar = [d for d in _active(session, None) if code[:6] in d.code][:MAX_CANDIDATES]
            where = f" en la norma {norma}" if norma else ""
            return _Resolved(
                "not_found",
                f"No hay un documento {code}{where} ni está citado",
                candidates=[_candidate(d, "parcial") for d in similar],
            )

    assert name is not None
    found = _by_name(documents, name, catalog_dir)
    if len(found) == 1:
        document = next(d for d in documents if node_key(d.norma, d.code) == found[0].id)
        return _Resolved(
            "found", f"Documento {document.code} de la norma {document.norma}", _ref(document)
        )
    if found:
        return _Resolved(
            "ambiguous",
            f"«{name}» coincide con {len(found)} documentos; elegir uno",
            candidates=found[:MAX_CANDIDATES],
        )
    return _Resolved("not_found", f"Ningún documento coincide con «{name}»", candidates=[])


# ----------------------------------------------------------------------------- referencias


def _pages(item: ReferenceItem) -> list[str]:
    seen: list[str] = []
    for occurrence in item.occurrences:
        if occurrence.page_number is None:
            continue
        label = f"{occurrence.page_number}{' (aprox.)' if occurrence.page_estimated else ''}"
        if label not in seen:
            seen.append(label)
    return seen


def _excerpt(item: ReferenceItem) -> str | None:
    for occurrence in item.occurrences:
        text = occurrence.evidence_excerpt or occurrence.raw_text
        if text:
            return text if len(text) <= EXCERPT_MAX_CHARS else text[: EXCERPT_MAX_CHARS - 1] + "…"
    return None


def _relation(item: ReferenceItem, include_excerpts: bool) -> Relation:
    return Relation(
        id=node_key(item.norma, item.code) if item.norma else item.code,
        code=item.code,
        norma=item.norma,
        title=item.title or item.title_hint,
        document_type=item.document_type,
        cross_norma=item.cross_norma,
        origin=_ORIGIN_LABEL.get(item.origin, "referencias"),
        confidence=item.confidence,
        declared_in_section=item.declared_in_section,
        resolved=item.resolved,
        candidate_normas=item.candidate_normas,
        pages=_pages(item),
        excerpt=_excerpt(item) if include_excerpts else None,
    )


def _summary(relations: Iterable[Relation]) -> ReferencesSummary:
    relations = list(relations)
    return ReferencesSummary(
        total=len(relations),
        cross_norma=sum(r.cross_norma for r in relations),
        by_norma=dict(sorted(Counter(r.norma or "(sin documento)" for r in relations).items())),
        by_origin=dict(sorted(Counter(r.origin for r in relations).items())),
    )


def document_references(
    session: Session,
    *,
    direction: Literal["cita", "lo citan"],
    code: str | None,
    name: str | None,
    norma: str | None,
    options: QueryOptions,
    catalog_dir: Path | None = None,
) -> ReferencesOutput:
    """Lo que el documento cita (``cita``) o quién lo cita (``lo citan``), en todas las normas."""
    resolved = resolve_document(session, code=code, name=name, norma=norma, catalog_dir=catalog_dir)
    if resolved.document is None:
        return ReferencesOutput(
            status=resolved.status,
            message=resolved.message,
            direction=direction,
            candidates=resolved.candidates or [],
        )
    document = resolved.document
    found = catalog.references_of(
        session,
        document.norma,
        document.code,
        origins=options.origins,
        min_confidence=options.min_confidence,
    )
    items = found.outgoing + found.unresolved if direction == "cita" else found.incoming
    relations = [_relation(item, options.include_excerpts) for item in items]
    if options.cross_norma_only:
        relations = [r for r in relations if r.cross_norma]
    summary = _summary(relations)
    who = "cita" if direction == "cita" else "lo citan"
    documents = len({r.id for r in relations})
    cross = len({r.id for r in relations if r.cross_norma})
    return ReferencesOutput(
        status="found",
        message=(
            f"{document.id}: {documents} documento(s) {who} ({cross} de otra norma); "
            f"{summary.total} relación(es) contando REFERENCIAS y texto por separado"
        ),
        direction=direction,
        document=document,
        relations=relations[: options.max_items],
        truncated=len(relations) > options.max_items,
        summary=summary,
    )


# ----------------------------------------------------------------------------- impacto


def citation_impact(
    session: Session,
    cache: GraphCache,
    *,
    code: str | None,
    name: str | None,
    norma: str | None,
    depth: int,
    max_depth: int,
    options: QueryOptions,
    catalog_dir: Path | None = None,
) -> ImpactOutput:
    """Impacto por citas: posibles documentos a revisar si cambia el documento, es decir,
    quienes lo citan directa o indirectamente (cruza normas), con la ruta que explica cada uno.
    No es el impacto por tema (componente de grafo de conocimiento, fuera de este repo)."""
    check_depth(depth, max_depth)
    resolved = resolve_document(session, code=code, name=name, norma=norma, catalog_dir=catalog_dir)
    if resolved.document is None:
        return ImpactOutput(
            status=resolved.status, message=resolved.message, candidates=resolved.candidates or []
        )
    document = resolved.document
    graph = cache.get(
        session, GraphFilters(origins=options.origins, min_confidence=options.min_confidence)
    )
    if document.id not in graph:
        return ImpactOutput(
            status="found",
            message=f"{document.id}: nadie lo cita",
            document=document,
            depth=depth,
        )
    result = impacted_by(graph, document.id, depth, max_depth=max_depth)
    items = [
        ImpactItem(
            id=item.node_id,
            code=item.code,
            norma=item.norma,
            title=item.title,
            document_type=item.document_type,
            depth=item.depth,
            relation="directo" if item.depth == 1 else "indirecto",
            path=list(item.path),
            cross_norma=bool(item.norma and document.norma and item.norma != document.norma),
            via_textual=item.via_textual,
            resolved=item.resolved,
        )
        for item in result.items
    ]
    if options.cross_norma_only:
        items = [item for item in items if item.cross_norma]
    kept = items[: options.max_items]
    direct = [i for i in kept if i.depth == 1]
    indirect = [i for i in kept if i.depth > 1]
    return ImpactOutput(
        status="found",
        message=(
            f"{document.id}: {sum(i.depth == 1 for i in items)} directo(s) y "
            f"{sum(i.depth > 1 for i in items)} indirecto(s) hasta profundidad {depth}"
        ),
        document=document,
        depth=depth,
        direct=direct,
        indirect=indirect,
        truncated=len(items) > options.max_items,
        by_norma=dict(sorted(Counter(i.norma or "(sin documento)" for i in items).items())),
    )


# ----------------------------------------------------------------------------- estado


def _as_utc(value: datetime) -> datetime:
    """SQLite no guarda la zona horaria: las fechas vuelven sin ella pero se escribieron en UTC
    (``models.base.utcnow``). El esquema de salida declara ``date-time`` (RFC 3339), que exige
    zona, así que se la explicita."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def trace_status(session: Session) -> StatusOutput:
    """Frescura de los datos: versión del grafo, última corrida y totales por norma."""
    run = session.scalar(select(IngestionRun).order_by(IngestionRun.id.desc()).limit(1))
    normas = list_normas(session)
    textual = (
        session.scalar(
            select(func.count())
            .select_from(DocumentReference)
            .where(DocumentReference.origin == ReferenceOrigin.TEXTUAL)
        )
        or 0
    )
    return StatusOutput(
        graph_version=get_graph_version(session),
        documents=sum(n.documents for n in normas),
        textual_references=textual,
        normas=[
            NormaInfo(
                name=n.name,
                documents=n.documents,
                references=n.references,
                cross_norma=n.cross_norma,
                unresolved=n.unresolved,
            )
            for n in normas
        ],
        last_run=(
            RunInfo(
                id=run.id,
                mode=run.mode.value,
                status=run.status.value,
                started_at=_as_utc(run.started_at),
                ended_at=_as_utc(run.ended_at) if run.ended_at is not None else None,
            )
            if run is not None
            else None
        ),
    )

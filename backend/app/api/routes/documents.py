"""Búsqueda, detalle, referencias, impacto y dependencias de documentos."""

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Query
from fastapi.responses import Response

from app.api.deps import (
    DEFAULT_PAGE_SIZE,
    CacheDep,
    MinConfidenceQuery,
    NormaQuery,
    OriginsQuery,
    PageDep,
    PageSizeDep,
    SessionDep,
    SettingsDep,
    origin_set,
)
from app.models import Confidence
from app.schemas.common import ErrorResponse, Page
from app.schemas.documents import (
    DocumentDetail,
    DocumentSummary,
    ExternalReferenceOut,
    ReferencesResponse,
)
from app.schemas.graph import RootOut, TraversalItemOut, TraversalResponse, TraversalSummary
from app.services import catalog
from app.services.graph import GraphFilters
from app.services.impact import (
    TraversalResult,
    dependencies_of,
    impact_to_csv,
    impacted_by,
    related_to_csv,
)

router = APIRouter(prefix="/documents", tags=["documentos"])
ERRORS = {
    400: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
}
TypesQuery = Annotated[
    list[str] | None, Query(description="Mostrar solo estos tipos (PR, PO…); se recorre por todos")
]
GroupsQuery = Annotated[
    list[str] | None, Query(description="Seguir solo relaciones de estos grupos")
]


@router.get("", response_model=Page[DocumentSummary], responses=ERRORS)
def search(
    session: SessionDep,
    query: Annotated[str | None, Query(description="Texto en código o título")] = None,
    norma: NormaQuery = None,
    type: Annotated[str | None, Query(description="Prefijo: PO, PR, ES…")] = None,
    system: Annotated[str | None, Query(description="Sistema: SGS, SGSA, SGC…")] = None,
    folder: Annotated[str | None, Query(description="Carpeta (prefijo de la ruta)")] = None,
    status: Annotated[str | None, Query(description="Estado de extracción")] = None,
    active: bool | None = True,
    sort: Annotated[
        catalog.SortField, Query(description="norma: por norma y nombre (por defecto)")
    ] = "norma",
    page: PageDep = 1,
    page_size: PageSizeDep = DEFAULT_PAGE_SIZE,
) -> Page[DocumentSummary]:
    items, total = catalog.search_documents(
        session,
        query=query,
        norma=norma,
        document_type=type,
        system=system,
        folder=folder,
        status=status,
        active=active,
        sort=sort,
        page=page,
        page_size=page_size,
    )
    return Page(items=items, total=total, page=page, page_size=page_size)


@router.get("/{code}", response_model=DocumentDetail, responses=ERRORS)
def detail(session: SessionDep, code: str, norma: NormaQuery = None) -> DocumentDetail:
    code = catalog.normalize_code(code)
    return catalog.get_document(session, catalog.resolve_norma(session, code, norma), code)


@router.get("/{code}/references", response_model=ReferencesResponse, responses=ERRORS)
def references(
    session: SessionDep,
    code: str,
    norma: NormaQuery = None,
    group: Annotated[str | None, Query(description="Solo este grupo")] = None,
    origins: OriginsQuery = None,
    min_confidence: MinConfidenceQuery = Confidence.LOW,
) -> ReferencesResponse:
    """Salientes (lo que cita), pendientes (citados sin documento) y entrantes (quién lo cita).

    Cada ítem indica su origen: la sección REFERENCIAS (``section``) o una mención en el cuerpo
    del texto (``textual``, con su confianza). Por defecto se devuelven todas las menciones,
    también las de confianza baja («posibles menciones»).
    """
    code = catalog.normalize_code(code)
    result = catalog.references_of(
        session,
        catalog.resolve_norma(session, code, norma),
        code,
        origins=origin_set(origins),
        min_confidence=min_confidence,
    )
    if group:
        result.outgoing = [r for r in result.outgoing if r.group == group]
        result.unresolved = [r for r in result.unresolved if r.group == group]
        result.incoming = [r for r in result.incoming if r.group == group]
    return result


def _traverse(
    session: SessionDep,
    settings: SettingsDep,
    cache: CacheDep,
    code: str,
    norma: str | None,
    depth: int | None,
    types: list[str] | None,
    groups: list[str] | None,
    origins: list[str] | None = None,
    min_confidence: Confidence = Confidence.MEDIUM,
    *,
    impact: bool,
) -> TraversalResult:
    node = catalog.resolve_node(session, catalog.normalize_code(code), norma)
    filters = GraphFilters(
        groups=frozenset(groups) if groups else None,
        origins=origin_set(origins),
        min_confidence=min_confidence,
    )
    traverse = impacted_by if impact else dependencies_of
    return traverse(
        cache.get(session, filters),
        node,
        depth if depth is not None else settings.default_depth,
        max_depth=settings.max_depth,
        types=frozenset(t.upper() for t in types) if types else None,
    )


def _response(result: TraversalResult) -> TraversalResponse:
    def items(selected: list) -> list[TraversalItemOut]:  # type: ignore[type-arg]
        return [
            TraversalItemOut(
                code=i.code,
                norma=i.norma,
                node_id=i.node_id,
                title=i.title,
                document_type=i.document_type,
                depth=i.depth,
                relation=i.relation,
                path=list(i.path),
                resolved=i.resolved,
                via_textual=i.via_textual,
            )
            for i in selected
        ]

    return TraversalResponse(
        kind=result.kind,
        root=RootOut(
            code=result.root_code,
            norma=result.root_norma,
            node_id=result.root_node_id,
            title=result.root_title,
            resolved=result.root_resolved,
        ),
        depth=result.depth,
        disclaimer=result.disclaimer,
        direct=items(result.direct),
        indirect=items(result.indirect),
        summary=TraversalSummary(**result.summary()),
    )


@router.get("/{code}/impact", response_model=TraversalResponse, responses=ERRORS)
def impact(
    session: SessionDep,
    settings: SettingsDep,
    cache: CacheDep,
    code: str,
    norma: NormaQuery = None,
    depth: int | None = None,
    types: TypesQuery = None,
    groups: GroupsQuery = None,
    origins: OriginsQuery = None,
    min_confidence: MinConfidenceQuery = Confidence.MEDIUM,
) -> TraversalResponse:
    """Posibles documentos a revisar si cambia ``code``: quienes lo citan, directa o
    indirectamente, con la ruta que explica cada caso."""
    args = (session, settings, cache, code, norma, depth, types, groups, origins, min_confidence)
    return _response(_traverse(*args, impact=True))


@router.get(
    "/{code}/impact.csv",
    responses={**ERRORS, 200: {"content": {"text/csv": {}}}},
    response_class=Response,
)
def impact_csv(
    session: SessionDep,
    settings: SettingsDep,
    cache: CacheDep,
    code: str,
    norma: NormaQuery = None,
    depth: int | None = None,
    types: TypesQuery = None,
    groups: GroupsQuery = None,
    origins: OriginsQuery = None,
    min_confidence: MinConfidenceQuery = Confidence.MEDIUM,
) -> Response:
    """El mismo impacto en CSV para Excel (UTF-8 con BOM, separador ``;``)."""
    args = (session, settings, cache, code, norma, depth, types, groups, origins, min_confidence)
    result = _traverse(*args, impact=True)
    return _csv_response(impact_to_csv(result), f"impacto-{result.root_code}.csv")


@router.get(
    "/{code}/related.csv",
    responses={**ERRORS, 200: {"content": {"text/csv": {}}}},
    response_class=Response,
)
def related_csv(
    session: SessionDep,
    settings: SettingsDep,
    cache: CacheDep,
    code: str,
    norma: NormaQuery = None,
    depth: int | None = None,
    citers: Annotated[
        bool, Query(description="Agregar quienes lo citan (posibles documentos a revisar)")
    ] = False,
    types: TypesQuery = None,
    groups: GroupsQuery = None,
    origins: OriginsQuery = None,
    min_confidence: MinConfidenceQuery = Confidence.MEDIUM,
) -> Response:
    """Documentos relacionados en CSV para Excel (UTF-8 con BOM, separador ``;``): los que
    ``code`` cita, directa o indirectamente, y con ``citers=true`` también quienes lo citan."""
    args = (session, settings, cache, code, norma, depth, types, groups, origins, min_confidence)
    cites = _traverse(*args, impact=False)
    cited_by = _traverse(*args, impact=True) if citers else None
    return _csv_response(related_to_csv(cites, cited_by), f"relacionados-{cites.root_code}.csv")


def _csv_response(text: str, filename: str) -> Response:
    return Response(
        content=text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/{code}/dependencies", response_model=TraversalResponse, responses=ERRORS)
def dependencies(
    session: SessionDep,
    settings: SettingsDep,
    cache: CacheDep,
    code: str,
    norma: NormaQuery = None,
    depth: int | None = None,
    types: TypesQuery = None,
    groups: GroupsQuery = None,
    origins: OriginsQuery = None,
    min_confidence: MinConfidenceQuery = Confidence.MEDIUM,
) -> TraversalResponse:
    """Documentos que ``code`` cita, directa o indirectamente."""
    args = (session, settings, cache, code, norma, depth, types, groups, origins, min_confidence)
    return _response(_traverse(*args, impact=False))


@router.get(
    "/{code}/external-references", response_model=list[ExternalReferenceOut], responses=ERRORS
)
def external_references(
    session: SessionDep, code: str, norma: NormaQuery = None
) -> list[ExternalReferenceOut]:
    """Citas a normas externas (ISO 9001:2015 §7.5.3…) encontradas en el cuerpo del documento."""
    code = catalog.normalize_code(code)
    return catalog.external_references_of(
        session, catalog.resolve_norma(session, code, norma), code
    )

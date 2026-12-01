"""Referencias textuales (menciones en el cuerpo) y citas a normas externas."""

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Query
from fastapi.responses import Response

from app.api.deps import MinConfidenceQuery, NormaQuery, SessionDep
from app.models import Confidence
from app.schemas.common import ErrorResponse
from app.schemas.documents import StandardCitationOut
from app.services import catalog
from app.services.textual_export import textual_rows, textual_to_csv

router = APIRouter(tags=["referencias textuales"])
ERRORS = {404: {"model": ErrorResponse}}


@router.get(
    "/references/textual.csv",
    responses={**ERRORS, 200: {"content": {"text/csv": {}}}},
    response_class=Response,
)
def textual_csv(
    session: SessionDep,
    norma: NormaQuery = None,
    min_confidence: MinConfidenceQuery = Confidence.LOW,
) -> Response:
    """Referencias textuales en CSV para Excel (UTF-8 con BOM, ``;``): una fila por mención,
    con página, sección, forma de la coincidencia, confianza y si está declarada en
    REFERENCIAS."""
    catalog.check_norma(session, norma)
    text = textual_to_csv(textual_rows(session, norma, min_confidence))
    filename = f"referencias-textuales{'-' + norma if norma else ''}.csv"
    return Response(
        content=text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/standards", response_model=list[StandardCitationOut], responses=ERRORS)
def standards(
    session: SessionDep,
    standard: Annotated[
        str | None, Query(description="Norma externa: «ISO 9001», «ISO/IEC 27001»…")
    ] = None,
    clause: Annotated[
        str | None, Query(description="Cláusula; incluye sus subcláusulas (7.5 -> 7.5.3)")
    ] = None,
    norma: NormaQuery = None,
) -> list[StandardCitationOut]:
    """Documentos que citan una norma externa o una de sus cláusulas: posibles documentos a
    revisar si esa norma cambia."""
    return catalog.standard_citations(session, standard=standard, clause=clause, norma=norma)

"""Servidor MCP de ISO Trace: tools de solo lectura para chatbots y asistentes.

Tools:
- ``get_document_citations``: lo que un documento cita (sección REFERENCIAS y menciones en el
  texto), en todas las normas.
- ``get_document_citers``: quién cita al documento (posibles documentos a revisar si cambia).
- ``get_citation_impact``: impacto por citas de modificar un documento (quienes lo citan,
  directa o indirectamente), con la ruta. No es el impacto por tema: ese vive en el MCP del
  componente de grafo de conocimiento.
- ``get_iso_trace_status``: frescura de los datos (última ingesta, versión del grafo).

Transportes: ``stdio`` (pruebas locales: MCP Inspector, Claude Desktop/Code) y Streamable HTTP
con token Bearer (``ISO_MCP_TOKEN``) para el chatbot. Cada llamada usa una sesión de solo
lectura sobre ``iso.db`` y deja una línea en ``ISO_LOG_DIR/mcp-AAAAMMDD.log`` (sin extractos).
"""

import hmac
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import Settings
from app.db import migrate
from app.db.session import get_engine, make_session_factory
from app.models import Confidence, ReferenceOrigin
from app.services import assistant
from app.services.assistant import (
    AssistantInputError,
    ImpactOutput,
    QueryOptions,
    ReferencesOutput,
    StatusOutput,
)
from app.services.catalog import UnknownNormaError
from app.services.graph import GraphCache
from app.services.impact import DepthOutOfRangeError
from app.services.run_log import format_fields, prune_logs

SERVER_NAME = "iso-trace"
AUDIT_LOGGER = "iso_trace.mcp"
AUDIT_PATTERN = "mcp-*.log"
INSTRUCTIONS = """\
ISO Trace conoce las relaciones entre los documentos del sistema de gestión ISO de la
organización (procedimientos, políticas, estándares, planillas), organizados por norma.

- Para saber qué documentos cita uno: get_document_citations.
- Para saber quién lo cita (posibles documentos a revisar si cambia): get_document_citers.
- Para el impacto por citas de modificar un documento, directo e indirecto, con la ruta:
  get_citation_impact.
- Para la fecha de los datos: get_iso_trace_status.

Preguntas por tema o concepto (un sistema, un proceso, un control: «si toco el acceso al
firewall…») no se responden con estas tools: usar la herramienta de impacto por tema si está
disponible.

Los documentos se piden por código (p. ej. PR-SGG-000), por nombre o por ambos; agregar la
norma si se conoce. Si la respuesta tiene status "ambiguous", preguntar al usuario cuál de los
candidatos quiso decir y volver a llamar con su código y norma. Una relación con origin
"referencias" está declarada en la sección REFERENCIAS; con origin "texto" se mencionó en el
cuerpo del documento. El impacto son posibles documentos a revisar, no una certeza.
Para el contenido de los documentos usar la búsqueda documental (RAG), no estas tools.
"""

_ORIGINS = {"referencias": ReferenceOrigin.SECTION, "texto": ReferenceOrigin.TEXTUAL}
_READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)
T = TypeVar("T")

CodeArg = Annotated[
    str | None,
    Field(description="Código del documento, p. ej. PR-SGG-000 (opcional si se da el nombre)"),
]
NameArg = Annotated[
    str | None,
    Field(description="Nombre o título del documento, completo o parcial (opcional con código)"),
]
NormaArg = Annotated[
    str | None,
    Field(
        description="Norma (carpeta raíz), p. ej. «SGSI ISO 27001». Necesaria si el código "
        "existe en varias normas"
    ),
]
OriginsArg = Annotated[
    list[Literal["referencias", "texto"]] | None,
    Field(
        description="Origen de las relaciones: «referencias» (sección REFERENCIAS) y/o «texto» "
        "(menciones en el cuerpo). Por defecto, ambos"
    ),
]
ConfidenceArg = Annotated[
    Literal["alta", "media", "baja"],
    Field(description="Confianza mínima de las menciones en el texto (por defecto «media»)"),
]
CrossArg = Annotated[bool, Field(description="Solo relaciones con documentos de otra norma")]
ExcerptsArg = Annotated[
    bool | None,
    Field(description="Incluir extractos de evidencia (por defecto, según el servidor)"),
]
MaxItemsArg = Annotated[
    int | None, Field(ge=1, le=500, description="Máximo de documentos en la respuesta")
]
DepthArg = Annotated[
    int, Field(ge=1, le=10, description="Saltos de citas a recorrer (1 = directos)")
]


# ----------------------------------------------------------------------------- auditoría


class AuditLog:
    """Una línea por llamada en ``ISO_LOG_DIR/mcp-AAAAMMDD.log``; nunca incluye extractos."""

    def __init__(self, log_dir: Path | None, *, keep_days: int = 0) -> None:
        self.log_dir = log_dir
        self.keep_days = keep_days
        self._logger = logging.getLogger(f"{AUDIT_LOGGER}.{id(self)}")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False
        self._day: date | None = None
        self._handler: logging.Handler | None = None

    def _ensure_handler(self) -> None:
        if self.log_dir is None or self._day == date.today():
            return
        self.close()
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._day = date.today()
        path = self.log_dir / f"mcp-{self._day:%Y%m%d}.log"
        self._handler = logging.FileHandler(path, encoding="utf-8")
        self._handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
        )
        self._logger.addHandler(self._handler)
        if self.keep_days:
            prune_logs(
                self.log_dir,
                keep=0,
                max_age_days=self.keep_days,
                exclude=path,
                pattern=AUDIT_PATTERN,
            )

    def record(self, level: int, tool: str, **fields: Any) -> None:
        self._ensure_handler()
        self._logger.log(level, format_fields(tool, fields))

    def close(self) -> None:
        if self._handler is not None:
            self._logger.removeHandler(self._handler)
            self._handler.close()
            self._handler = None


# ----------------------------------------------------------------------------- servidor


def build_server(settings: Settings, engine: Engine | None = None) -> MCPServer:
    """Servidor MCP con las tools de ISO Trace sobre la base de ``settings``."""
    engine = engine or get_engine(settings.database_url)
    if migrate.current_revision(settings.database_url) != migrate.head_revision(
        settings.database_url
    ):
        raise RuntimeError(
            "La base no está inicializada o está desactualizada: ejecutar 'iso-trace db init'"
        )
    factory = make_session_factory(engine)
    cache = GraphCache()
    audit = AuditLog(settings.log_dir, keep_days=settings.log_max_age_days)
    server = MCPServer(
        SERVER_NAME,
        title="ISO Trace",
        description="Trazabilidad de referencias entre documentos ISO",
        instructions=INSTRUCTIONS,
        version="1.0",
        log_level="WARNING",
    )

    @contextmanager
    def read_only() -> Iterator[Session]:
        with factory() as session:
            try:
                yield session
            finally:
                session.rollback()

    def call(tool: str, params: dict[str, Any], work: Callable[[Session], T]) -> T:
        started = time.monotonic()
        logged = {k: v for k, v in params.items() if v not in (None, False, [])}
        try:
            with read_only() as session:
                result = work(session)
        except (AssistantInputError, DepthOutOfRangeError, UnknownNormaError) as exc:
            audit.record(logging.WARNING, tool, estado="invalido", error=str(exc), **logged)
            raise ToolError(str(exc)) from exc
        except Exception as exc:
            audit.record(logging.ERROR, tool, estado="error", error=type(exc).__name__, **logged)
            raise
        status = getattr(result, "status", "ok")
        count = _result_count(result)
        audit.record(
            logging.INFO,
            tool,
            estado=status,
            resultados=count,
            ms=round((time.monotonic() - started) * 1000),
            **logged,
        )
        return result

    def options(
        origins: list[str] | None,
        min_confidence: str,
        cross_norma_only: bool,
        include_excerpts: bool | None,
        max_items: int | None,
    ) -> QueryOptions:
        return QueryOptions(
            origins=frozenset(_ORIGINS[o] for o in origins) if origins else None,
            min_confidence=Confidence(min_confidence),
            cross_norma_only=cross_norma_only,
            include_excerpts=(
                settings.mcp_include_excerpts if include_excerpts is None else include_excerpts
            ),
            max_items=max_items or settings.mcp_max_items,
        )

    @server.tool(annotations=_READ_ONLY)
    def get_document_citations(
        code: CodeArg = None,
        name: NameArg = None,
        norma: NormaArg = None,
        origins: OriginsArg = None,
        min_confidence: ConfidenceArg = "media",
        cross_norma_only: CrossArg = False,
        include_excerpts: ExcerptsArg = None,
        max_items: MaxItemsArg = None,
    ) -> ReferencesOutput:
        """Documentos que CITA un documento (referencias salientes), en todas las normas.

        Cada relación indica la norma del documento citado, si es de otra norma (cross_norma),
        si está declarada en la sección REFERENCIAS o mencionada en el texto, la confianza de
        la mención y las páginas. Si el documento es ambiguo devuelve candidatos.
        """
        opts = options(origins, min_confidence, cross_norma_only, include_excerpts, max_items)
        return call(
            "get_document_citations",
            {
                "code": code,
                "name": name,
                "norma": norma,
                "origins": origins,
                "min_confidence": min_confidence,
                "cross_norma_only": cross_norma_only,
            },
            lambda s: assistant.document_references(
                s,
                direction="cita",
                code=code,
                name=name,
                norma=norma,
                options=opts,
                catalog_dir=settings.catalog_dir,
            ),
        )

    @server.tool(annotations=_READ_ONLY)
    def get_document_citers(
        code: CodeArg = None,
        name: NameArg = None,
        norma: NormaArg = None,
        origins: OriginsArg = None,
        min_confidence: ConfidenceArg = "media",
        cross_norma_only: CrossArg = False,
        include_excerpts: ExcerptsArg = None,
        max_items: MaxItemsArg = None,
    ) -> ReferencesOutput:
        """Documentos que CITAN a un documento (referencias entrantes), en todas las normas.

        Son los posibles documentos a revisar si ese documento cambia. Cada relación indica la
        norma de quien cita, si es de otra norma, si lo declara en REFERENCIAS o lo menciona en
        el texto, y las páginas. Si el documento es ambiguo devuelve candidatos.
        """
        opts = options(origins, min_confidence, cross_norma_only, include_excerpts, max_items)
        return call(
            "get_document_citers",
            {
                "code": code,
                "name": name,
                "norma": norma,
                "origins": origins,
                "min_confidence": min_confidence,
                "cross_norma_only": cross_norma_only,
            },
            lambda s: assistant.document_references(
                s,
                direction="lo citan",
                code=code,
                name=name,
                norma=norma,
                options=opts,
                catalog_dir=settings.catalog_dir,
            ),
        )

    @server.tool(annotations=_READ_ONLY)
    def get_citation_impact(
        code: CodeArg = None,
        name: NameArg = None,
        norma: NormaArg = None,
        depth: DepthArg = 2,
        origins: OriginsArg = None,
        min_confidence: ConfidenceArg = "media",
        cross_norma_only: CrossArg = False,
        max_items: MaxItemsArg = None,
    ) -> ImpactOutput:
        """Impacto POR CITAS de modificar un documento: quienes lo citan directa (profundidad 1)
        o indirectamente (2 o más), cruzando normas, con la ruta de citas que lo explica.

        No responde preguntas por tema («si toco el firewall…»): esas van a la tool de impacto
        por tema del otro servidor. Son POSIBLES documentos a revisar, no una certeza. Si el
        documento es ambiguo devuelve candidatos.
        """
        opts = options(origins, min_confidence, cross_norma_only, False, max_items)
        return call(
            "get_citation_impact",
            {
                "code": code,
                "name": name,
                "norma": norma,
                "depth": depth,
                "origins": origins,
                "min_confidence": min_confidence,
                "cross_norma_only": cross_norma_only,
            },
            lambda s: assistant.citation_impact(
                s,
                cache,
                code=code,
                name=name,
                norma=norma,
                depth=depth,
                max_depth=settings.max_depth,
                options=opts,
                catalog_dir=settings.catalog_dir,
            ),
        )

    @server.tool(annotations=_READ_ONLY)
    def get_iso_trace_status() -> StatusOutput:
        """Estado de los datos de ISO Trace: última ingesta (fecha y estado), versión del grafo
        y documentos y referencias por norma. Útil para decir qué tan actualizada está la
        información."""
        return call("get_iso_trace_status", {}, assistant.trace_status)

    server.audit = audit  # type: ignore[attr-defined]  # para cerrarlo en las pruebas
    return server


def _result_count(result: object) -> int | None:
    if isinstance(result, ReferencesOutput):
        return len(result.relations) if result.status == "found" else len(result.candidates)
    if isinstance(result, ImpactOutput):
        return (
            len(result.direct) + len(result.indirect)
            if result.status == "found"
            else len(result.candidates)
        )
    if isinstance(result, StatusOutput):
        return result.documents
    return None


# ----------------------------------------------------------------------------- HTTP


class BearerTokenMiddleware:
    """Exige ``Authorization: Bearer <token>`` en cada solicitud HTTP (401 si falta o no
    coincide). El resto de los mensajes ASGI (lifespan) pasan sin cambios."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            supplied = headers.get(b"authorization", b"")
            if not hmac.compare_digest(supplied, self._expected):
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"www-authenticate", b'Bearer realm="iso-trace"'),
                        ],
                    }
                )
                await send(
                    {
                        "type": "http.response.body",
                        "body": b'{"error": "unauthorized", "message": "Falta un token valido"}',
                    }
                )
                return
        await self.app(scope, receive, send)


def http_app(
    server: MCPServer, *, token: str | None, host: str, insecure_local: bool = False
) -> ASGIApp:
    """App ASGI de Streamable HTTP en ``/mcp``, protegida con token salvo ``insecure_local``."""
    if not token and not (insecure_local and host in ("127.0.0.1", "localhost", "::1")):
        raise RuntimeError(
            "El transporte HTTP exige ISO_MCP_TOKEN (o --insecure-local escuchando en 127.0.0.1)"
        )
    app = server.streamable_http_app(host=host, stateless_http=True)
    return BearerTokenMiddleware(app, token) if token else app

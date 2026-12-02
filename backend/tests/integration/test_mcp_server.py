"""Servidor MCP de ISO Trace: tools en proceso, HTTP con token, auditoría y CLI.

Corpus (normas A y B): A/PR-SGG-000 cita ES-SGC-001 en REFERENCIAS y menciona en el cuerpo
(pág. 2) a PR-SGG-101 por nombre, a B/PR-SGG-200 por código y a ES-SGC-001; ES-SGC-001 también
existe en B (código ambiguo sin norma).
"""

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.server import MCPServer
from sqlalchemy import Engine
from starlette.testclient import TestClient
from typer.testing import CliRunner

from app.cli import app as cli
from app.config import Settings
from app.db.session import make_session_factory
from app.ingestion.config import ExtractionConfig
from app.mcp_server import build_server, http_app
from app.models import IngestionRun, RunMode, RunStatus
from app.services.ingest import IngestionService, IngestOptions
from tests.fixtures.builders import Line, build_pdf, heading
from tests.integration.test_textual import write_corpus

TOOLS = {
    "get_document_citations",
    "get_document_citers",
    "get_citation_impact",
    "get_iso_trace_status",
}


@pytest.fixture
def settings(tmp_path: Path, db_url: str, migrated_engine: Engine) -> Settings:
    docs = tmp_path / "documents"
    (docs / "A").mkdir(parents=True)
    (docs / "B").mkdir(parents=True)
    write_corpus(docs)
    build_pdf(
        docs / "B" / "ES-SGC-001-01 Política de Calidad B.pdf",
        [[heading("4 REFERENCIAS"), heading("5 HISTORIAL"), Line("01 Emisión")]],
    )
    catalog_dir = tmp_path / "catalog"
    IngestionService(
        migrated_engine, docs, ExtractionConfig(), catalog_dir=catalog_dir
    ).ingest_path(docs, IngestOptions())
    return Settings(
        _env_file=None,
        database_url=db_url,
        documents_dir=docs,
        catalog_dir=catalog_dir,
        log_dir=tmp_path / "logs",
        mcp_max_items=50,
    )


@pytest.fixture
def server(settings: Settings, migrated_engine: Engine) -> MCPServer:
    return build_server(settings, migrated_engine)


def call(server: MCPServer, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    async def run() -> dict[str, Any]:
        async with Client(server) as client:
            result = await client.call_tool(tool, arguments)
            assert not result.is_error, result.content
            assert result.structured_content is not None
            return result.structured_content

    return asyncio.run(run())


def call_error(server: MCPServer, tool: str, arguments: dict[str, Any]) -> str:
    async def run() -> str:
        async with Client(server) as client:
            result = await client.call_tool(tool, arguments)
            assert result.is_error
            return result.content[0].text  # type: ignore[union-attr]

    return asyncio.run(run())


def by_id(relations: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(r["id"], r["origin"]): r for r in relations}


def test_lists_the_four_read_only_tools(server: MCPServer) -> None:
    async def run() -> list[Any]:
        async with Client(server) as client:
            return (await client.list_tools()).tools

    tools = {tool.name: tool for tool in asyncio.run(run())}

    assert set(tools) == TOOLS
    citers = tools["get_document_citers"]
    assert {"code", "name", "norma", "origins", "min_confidence"} <= set(
        citers.input_schema["properties"]
    )
    assert citers.output_schema is not None
    assert citers.annotations is not None and citers.annotations.read_only_hint is True
    assert "QUIÉN" in (citers.description or "").upper() or "CITAN" in (citers.description or "")
    # El impacto de este servidor es por citas; las preguntas por tema van a otro MCP.
    impact = (tools["get_citation_impact"].description or "").lower()
    assert "por citas" in impact and "por tema" in impact


def test_citations_by_code_mark_origin_norma_and_pages(server: MCPServer) -> None:
    result = call(server, "get_document_citations", {"code": "PR-SGG-000", "norma": "A"})

    assert result["status"] == "found"
    assert result["schema_version"] == "1.0"
    assert result["document"]["id"] == "A/PR-SGG-000"
    relations = by_id(result["relations"])
    assert ("A/ES-SGC-001", "referencias") in relations
    assert ("A/ES-SGC-001", "texto") in relations
    compras = relations[("B/PR-SGG-200", "texto")]
    assert compras["cross_norma"] is True
    assert compras["pages"] == ["2"]
    assert compras["excerpt"]
    assert result["summary"]["cross_norma"] == 1
    assert result["summary"]["by_norma"]["B"] == 1


def test_citers_by_name(server: MCPServer) -> None:
    result = call(server, "get_document_citers", {"name": "procedimiento de gestion del personal"})

    assert result["document"]["id"] == "A/PR-SGG-101"
    (relation,) = result["relations"]
    assert (relation["id"], relation["origin"], relation["declared_in_section"]) == (
        "A/PR-SGG-000",
        "texto",
        False,
    )


def test_ambiguous_code_returns_candidates_and_norma_resolves_it(server: MCPServer) -> None:
    ambiguous = call(server, "get_document_citers", {"code": "es-sgc-001"})

    assert ambiguous["status"] == "ambiguous"
    assert {c["id"] for c in ambiguous["candidates"]} == {"A/ES-SGC-001", "B/ES-SGC-001"}
    assert ambiguous["relations"] == []

    resolved = call(server, "get_document_citers", {"code": "ES-SGC-001", "norma": "A"})
    assert resolved["status"] == "found"
    assert {r["id"] for r in resolved["relations"]} == {"A/PR-SGG-000"}


def test_name_disambiguates_a_code_present_in_two_normas(server: MCPServer) -> None:
    result = call(
        server, "get_document_citers", {"code": "ES-SGC-001", "name": "Política de Calidad B"}
    )
    assert result["document"]["id"] == "B/ES-SGC-001"


def test_not_found_and_invalid_input(server: MCPServer) -> None:
    missing = call(server, "get_document_citations", {"code": "XX-ABC-999"})
    assert missing["status"] == "not_found"

    message = call_error(server, "get_document_citations", {})
    assert "código" in message.lower()


def test_filters_truncation_and_excerpts(server: MCPServer) -> None:
    only_cross = call(
        server,
        "get_document_citations",
        {"code": "PR-SGG-000", "norma": "A", "cross_norma_only": True},
    )
    assert [r["id"] for r in only_cross["relations"]] == ["B/PR-SGG-200"]

    only_section = call(
        server,
        "get_document_citations",
        {"code": "PR-SGG-000", "norma": "A", "origins": ["referencias"]},
    )
    assert {r["origin"] for r in only_section["relations"]} == {"referencias"}

    truncated = call(
        server,
        "get_document_citations",
        {"code": "PR-SGG-000", "norma": "A", "max_items": 1, "include_excerpts": False},
    )
    assert truncated["truncated"] is True
    assert len(truncated["relations"]) == 1
    assert truncated["relations"][0]["excerpt"] is None
    assert truncated["summary"]["total"] > 1  # el resumen cuenta todo, no solo lo devuelto


def test_impact_crosses_normas_via_textual_mentions(server: MCPServer) -> None:
    result = call(server, "get_citation_impact", {"code": "PR-SGG-200", "depth": 2})

    assert result["document"]["id"] == "B/PR-SGG-200"
    (direct,) = result["direct"]
    assert (direct["id"], direct["cross_norma"], direct["via_textual"]) == (
        "A/PR-SGG-000",
        True,
        True,
    )
    assert direct["path"] == ["PR-SGG-000", "PR-SGG-200"]
    assert "Posibles documentos a revisar" in result["notice"]

    section_only = call(
        server, "get_citation_impact", {"code": "PR-SGG-200", "origins": ["referencias"]}
    )
    assert section_only["direct"] == []
    # La profundidad se valida en el esquema de la tool (1..10).
    assert "depth" in call_error(server, "get_citation_impact", {"code": "PR-SGG-200", "depth": 0})


def test_status(server: MCPServer) -> None:
    result = call(server, "get_iso_trace_status", {})

    assert result["documents"] == 5
    assert result["textual_references"] >= 3
    assert {n["name"] for n in result["normas"]} == {"A", "B"}
    assert result["last_run"]["status"] == "completed"
    # RFC 3339 (format: date-time) exige zona horaria: SQLite las devuelve sin ella, en UTC.
    for field in ("started_at", "ended_at"):
        stamp = datetime.fromisoformat(result["last_run"][field].replace("Z", "+00:00"))
        assert stamp.utcoffset() == timedelta(0), result["last_run"][field]


def test_status_running_run_keeps_ended_at_null(server: MCPServer, migrated_engine: Engine) -> None:
    with make_session_factory(migrated_engine)() as session, session.begin():
        session.add(IngestionRun(mode=RunMode.FULL, root_path="x", status=RunStatus.RUNNING))

    last_run = call(server, "get_iso_trace_status", {})["last_run"]

    assert last_run["status"] == "running"
    assert last_run["ended_at"] is None
    assert last_run["started_at"].endswith(("Z", "+00:00"))


def test_audit_log_has_one_line_per_call_without_excerpts(
    server: MCPServer, settings: Settings
) -> None:
    call(server, "get_document_citations", {"code": "PR-SGG-000", "norma": "A"})
    call(server, "get_document_citers", {"code": "ES-SGC-001"})

    (log,) = settings.log_dir.glob("mcp-*.log")  # type: ignore[union-attr]
    lines = log.read_text("utf-8").splitlines()
    assert any(
        "get_document_citations estado=found" in line and "code=PR-SGG-000" in line
        for line in lines
    )
    assert any("get_document_citers estado=ambiguous" in line for line in lines)
    assert "Al modificar" not in log.read_text("utf-8")


# ----------------------------------------------------------------------------- HTTP


def test_http_requires_a_token(server: MCPServer) -> None:
    with pytest.raises(RuntimeError, match="ISO_MCP_TOKEN"):
        http_app(server, token=None, host="0.0.0.0")
    with pytest.raises(RuntimeError, match="ISO_MCP_TOKEN"):
        http_app(server, token=None, host="0.0.0.0", insecure_local=True)
    assert http_app(server, token=None, host="127.0.0.1", insecure_local=True) is not None


def test_http_rejects_missing_or_wrong_token_and_accepts_the_right_one(server: MCPServer) -> None:
    app = http_app(server, token="secreto", host="127.0.0.1")
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1"},
        },
    }
    headers = {"Accept": "application/json, text/event-stream", "Host": "127.0.0.1:8765"}
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.post("/mcp", json=initialize, headers=headers).status_code == 401
        wrong = {**headers, "Authorization": "Bearer otro"}
        assert client.post("/mcp", json=initialize, headers=wrong).status_code == 401
        good = {**headers, "Authorization": "Bearer secreto"}
        response = client.post("/mcp", json=initialize, headers=good)
    assert response.status_code == 200, response.text
    assert "iso-trace" in response.text


# ----------------------------------------------------------------------------- CLI


def test_cli_check(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ISO_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("ISO_DOCUMENTS_DIR", str(settings.documents_dir))
    monkeypatch.setenv("ISO_CATALOG_DIR", str(settings.catalog_dir))

    result = CliRunner().invoke(cli, ["mcp", "check", "--code", "PR-SGG-200"])

    assert result.exit_code == 0, result.output
    assert "Tools: get_document_citations" in result.output
    assert "ok    get_citation_impact" in result.output
    assert "B/PR-SGG-200: 1 documento(s) lo citan (1 de otra norma)" in result.output


def test_cli_serve_http_refuses_without_token(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ISO_DATABASE_URL", settings.database_url)

    result = CliRunner().invoke(cli, ["mcp", "serve", "--host", "0.0.0.0"])

    assert result.exit_code == 2
    assert "ISO_MCP_TOKEN" in result.output


def test_cli_check_remote_reports_an_unreachable_server(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    with socket.socket() as probe:  # un puerto libre: nadie escucha ahí
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setenv("ISO_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("ISO_MCP_URL", f"http://127.0.0.1:{port}/mcp")
    monkeypatch.setenv("ISO_MCP_TOKEN", "secreto")

    result = CliRunner().invoke(cli, ["mcp", "check", "--remote", "--code", "PR-SGG-200"])

    assert result.exit_code == 1
    assert "no se pudo conectar" in result.output
    assert f"127.0.0.1:{port}/mcp" in result.output


def test_remote_error_messages() -> None:
    from app.cli import McpUnauthorizedError, _remote_error

    url = "http://x/mcp"
    nested = ExceptionGroup("grupo", [ExceptionGroup("interno", [McpUnauthorizedError()])])
    assert "rechazó el token (401)" in _remote_error(nested, url)
    assert "no se pudo conectar" in _remote_error(ConnectionRefusedError("refused"), url)
    assert "falló la conexión" in _remote_error(RuntimeError("otra cosa"), url)

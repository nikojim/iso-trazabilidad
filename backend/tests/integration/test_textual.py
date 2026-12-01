"""Catálogo por norma, referencias textuales y lista maestra sobre documentos sintéticos."""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.db.session import make_session_factory
from app.ingestion.config import ExtractionConfig
from app.models import (
    Confidence,
    Document,
    DocumentReference,
    ExternalReference,
    IngestionRun,
    QualityIssue,
    ReferenceOrigin,
    RunMode,
)
from app.services.catalog_file import read_catalog, write_catalog
from app.services.ingest import IngestionService, IngestOptions
from app.services.textual_export import textual_rows, textual_to_csv
from tests.fixtures.builders import Line, build_pdf, heading, ref

INCREMENTAL = IngestOptions(incremental=True)


@pytest.fixture
def docs(tmp_path: Path) -> Path:
    root = tmp_path / "documents"
    (root / "A").mkdir(parents=True)
    (root / "B").mkdir(parents=True)
    return root


@pytest.fixture
def catalog_dir(tmp_path: Path) -> Path:
    return tmp_path / "catalog"


@pytest.fixture
def service(migrated_engine: Engine, docs: Path, catalog_dir: Path) -> IngestionService:
    return IngestionService(migrated_engine, docs, ExtractionConfig(), catalog_dir=catalog_dir)


@pytest.fixture
def db(migrated_engine: Engine) -> Callable[[], Session]:
    return make_session_factory(migrated_engine)


def write_corpus(docs: Path) -> None:
    """A/PR-SGG-000 menciona en su cuerpo a dos documentos: uno por nombre (pág. 2, con
    disparador) y otro por código con sección; además cita uno en REFERENCIAS."""
    build_pdf(
        docs / "A" / "PR-SGG-000-01 Control de Documentos.pdf",
        [
            [
                heading("1 OBJETIVO"),
                Line("Controlar los documentos del sistema conforme a ISO 9001:2015,"),
                Line("cláusula 7.5.3 de la norma."),
                heading("4 REFERENCIAS"),
                ref("ES-SGC-001", "Política de la Calidad"),
                heading("5 HISTORIAL"),
                Line("01 Emisión inicial"),
            ],
            [
                heading("6 DESCRIPCIÓN"),
                Line("Al modificar esta sección también se debería modificar el"),
                Line("Procedimiento de Gestión del Personal."),
                Line("Ver punto 5.2 del [PR-SGG-200] para las compras."),
                Line("La Política de la Calidad aplica a todos."),
            ],
        ],
    )
    build_pdf(
        docs / "A" / "PR-SGG-101-02 Procedimiento de Gestión del Personal.pdf",
        [[heading("4 REFERENCIAS"), heading("5 HISTORIAL"), Line("02 Revisión")]],
    )
    build_pdf(
        docs / "A" / "ES-SGC-001-03 Política de la Calidad.pdf",
        [[heading("4 REFERENCIAS"), heading("5 HISTORIAL"), Line("03 Revisión")]],
    )
    build_pdf(
        docs / "B" / "PR-SGG-200-01 Compras de Insumos.pdf",
        [[heading("4 REFERENCIAS"), heading("5 HISTORIAL"), Line("01 Emisión")]],
    )


def textual_of(session: Session, code: str) -> dict[str, DocumentReference]:
    document = session.scalar(select(Document).where(Document.code == code))
    assert document is not None
    return {
        ref.target_code: ref
        for ref in document.outgoing_references
        if ref.origin is ReferenceOrigin.TEXTUAL
    }


def test_ingest_writes_catalog_per_norma(
    service: IngestionService, docs: Path, catalog_dir: Path
) -> None:
    write_corpus(docs)
    report = service.ingest_path(docs, IngestOptions())

    assert sorted(c.norma for c in report.catalog) == ["A", "B"]
    catalog = read_catalog(catalog_dir / "A.csv", "A")
    assert set(catalog.entries) == {"PR-SGG-000", "PR-SGG-101", "ES-SGC-001"}
    entry = catalog.entries["PR-SGG-101"]
    assert entry.name == "Procedimiento de Gestión del Personal"
    assert entry.last_processed  # fecha de último procesamiento
    raw = (catalog_dir / "A.csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # UTF-8 con BOM para Excel
    assert raw.splitlines()[0].decode("utf-8-sig") == (
        "codigo;nombre;alias;ultimo_procesamiento;estado"
    )
    assert (catalog_dir / "exclusiones.txt").is_file()


def test_textual_references_by_name_and_code_with_pages(
    service: IngestionService, docs: Path, db: Callable[[], Session]
) -> None:
    write_corpus(docs)
    report = service.ingest_path(docs, IngestOptions())

    assert report.textual is not None
    with db() as session:
        textual = textual_of(session, "PR-SGG-000")
        personal = textual["PR-SGG-101"]
        occurrence = personal.occurrences[0]
        assert occurrence.page_number == 2
        assert occurrence.matched_by == "nombre"
        assert occurrence.trigger == "modificar"
        assert personal.confidence is Confidence.HIGH
        assert occurrence.section_heading == "6 DESCRIPCIÓN"
        # Por código, con la sección citada del destino, resuelto en otra norma.
        compras = textual["PR-SGG-200"]
        assert compras.occurrences[0].matched_by == "codigo"
        assert compras.occurrences[0].target_section == "5.2"
        assert compras.target_document_id is not None
        # Citado en REFERENCIAS y mencionado en el texto: dos relaciones, una por origen.
        assert "ES-SGC-001" in textual
        origins = {
            r.origin
            for r in session.scalars(
                select(DocumentReference).where(DocumentReference.target_code == "ES-SGC-001")
            )
        }
        assert origins == {ReferenceOrigin.SECTION, ReferenceOrigin.TEXTUAL}
        # La sección REFERENCIAS no genera menciones textuales.
        section_pages = {o.page_number for o in textual["ES-SGC-001"].occurrences}
        assert section_pages == {2}
        # Norma externa con cláusula.
        external = session.scalars(select(ExternalReference)).all()
        assert [(e.standard, e.year, e.clause) for e in external] == [("ISO 9001", "2015", "7.5.3")]


def test_manual_catalog_edits_survive_and_trigger_rescan(
    service: IngestionService, docs: Path, catalog_dir: Path, db: Callable[[], Session]
) -> None:
    write_corpus(docs)
    service.ingest_path(docs, IngestOptions())

    path = catalog_dir / "A.csv"
    catalog = read_catalog(path, "A")
    catalog.entries["ES-SGC-001"].name = "Política de la Calidad corporativa"
    catalog.entries["ES-SGC-001"].aliases = ("Política de la Calidad", "PCAL")
    write_catalog(path, catalog)

    report = service.ingest_path(docs, INCREMENTAL)

    assert report.count("skipped") == 4  # ningún archivo cambió
    assert report.textual is not None and report.textual.count("scanned") == 4
    edited = read_catalog(path, "A").entries["ES-SGC-001"]
    assert edited.name == "Política de la Calidad corporativa"  # gana el archivo
    assert edited.aliases == ("Política de la Calidad", "PCAL")
    with db() as session:
        occurrence = textual_of(session, "PR-SGG-000")["ES-SGC-001"].occurrences[0]
        assert occurrence.matched_by == "alias"

    again = service.ingest_path(docs, INCREMENTAL)
    assert again.textual is not None and again.textual.count("scanned") == 0


def test_exclusions_and_retired_documents(
    service: IngestionService, docs: Path, catalog_dir: Path, db: Callable[[], Session]
) -> None:
    write_corpus(docs)
    service.ingest_path(docs, IngestOptions())
    (catalog_dir / "exclusiones.txt").write_text(
        "Procedimiento de Gestión del Personal\n", encoding="utf-8"
    )
    (docs / "A" / "ES-SGC-001-03 Política de la Calidad.pdf").unlink()

    service.ingest_path(docs, IngestOptions())

    assert read_catalog(catalog_dir / "A.csv", "A").entries["ES-SGC-001"].state.value == "baja"
    with db() as session:
        textual = textual_of(session, "PR-SGG-000")
        assert "PR-SGG-101" not in textual  # excluido
        assert "ES-SGC-001" not in textual  # de baja: su nombre ya no se busca


def test_scan_textual_command_and_csv(
    service: IngestionService, docs: Path, db: Callable[[], Session]
) -> None:
    write_corpus(docs)
    service.ingest_path(docs, IngestOptions())

    report = service.scan_textual(force=True)

    assert report.mode is RunMode.TEXTUAL
    assert report.textual is not None and report.textual.count("scanned") == 4
    with db() as session:
        run = session.get(IngestionRun, report.run_id)
        assert run is not None and run.textual_references_count == 3
        rows = textual_rows(session, "A")
        csv = textual_to_csv(rows)
    assert csv.startswith("﻿")
    assert "PR-SGG-101" in csv and "modificar" in csv
    declared = {row.target_code: row.declared for row in rows}
    assert declared["ES-SGC-001"] is True
    assert declared["PR-SGG-101"] is False


def test_failed_read_keeps_textual_references(
    service: IngestionService, docs: Path, db: Callable[[], Session]
) -> None:
    write_corpus(docs)
    service.ingest_path(docs, IngestOptions())
    path = docs / "A" / "PR-SGG-000-01 Control de Documentos.pdf"
    path.write_bytes(b"no es un pdf")

    service.ingest_path(docs, IngestOptions())

    with db() as session:
        assert "PR-SGG-101" in textual_of(session, "PR-SGG-000")


def test_master_list_validation(
    service: IngestionService, docs: Path, db: Callable[[], Session]
) -> None:
    write_corpus(docs)
    build_pdf(
        docs / "A" / "LC-SGSA-915-02 Tabla de Documentos.pdf",
        [
            [
                heading("1 LISTADO"),
                Line("PR-SGG-000 Control de Documentos 01"),
                Line("PR-SGG-101 Procedimiento de Gestión del Personal 02"),
                Line("ES-SGC-001 Manual de Bienvenida 03"),
                Line("PR-SGG-999 Procedimiento que no existe 01"),
            ]
        ],
    )
    service.ingest_path(docs, IngestOptions())

    report = service.validate_master_list(code="LC-SGSA-915")

    result = report.master_lists[0]
    assert result.norma == "A"
    assert [e.code for e in result.missing] == ["PR-SGG-999"]
    assert [c for c, _, _ in result.mismatched] == ["ES-SGC-001"]
    assert result.unlisted == []
    with db() as session:
        types = {
            issue.issue_type
            for issue in session.scalars(
                select(QualityIssue).where(QualityIssue.resolved_at.is_(None))
            )
        }
    assert {"master_list_missing_document", "master_list_title_mismatch"} <= types


def test_without_catalog_dir_nothing_changes(migrated_engine: Engine, docs: Path) -> None:
    write_corpus(docs)
    plain = IngestionService(migrated_engine, docs, ExtractionConfig())
    report = plain.ingest_path(docs, IngestOptions())
    assert report.catalog == [] and report.textual is None


def test_textual_not_declared_issue(
    service: IngestionService, docs: Path, db: Callable[[], Session]
) -> None:
    from app.services.validation import derived_issues

    write_corpus(docs)
    service.ingest_path(docs, IngestOptions())

    with db() as session:
        found = {
            (issue.code, issue.details["target"]): issue
            for issue in derived_issues(session)
            if issue.type == "textual_not_declared"
        }
    # Menciona PR-SGG-101 (pág. 2) y PR-SGG-200 sin declararlos; ES-SGC-001 sí está declarado.
    assert set(found) == {("PR-SGG-000", "PR-SGG-101"), ("PR-SGG-000", "PR-SGG-200")}
    assert "pág. 2" in found[("PR-SGG-000", "PR-SGG-101")].message


@pytest.fixture
def api(service: IngestionService, docs: Path, db_url: str) -> Iterator[TestClient]:
    from app.api.main import create_app
    from app.config import Settings

    write_corpus(docs)
    service.ingest_path(docs, IngestOptions())
    settings = Settings(_env_file=None, database_url=db_url, documents_dir=docs)
    with TestClient(create_app(settings)) as client:
        yield client


def test_api_references_by_origin_and_confidence(api: TestClient) -> None:
    refs = api.get("/api/documents/PR-SGG-000/references").json()
    by_origin = {(r["code"], r["origin"]): r for r in refs["outgoing"]}

    assert ("ES-SGC-001", "section") in by_origin
    textual = by_origin[("PR-SGG-101", "textual")]
    assert textual["confidence"] == "alta"
    assert textual["declared_in_section"] is False
    occurrence = textual["occurrences"][0]
    assert (occurrence["page_number"], occurrence["matched_by"], occurrence["trigger"]) == (
        2,
        "nombre",
        "modificar",
    )
    assert by_origin[("ES-SGC-001", "textual")]["declared_in_section"] is True

    only_section = api.get(
        "/api/documents/PR-SGG-000/references", params={"origins": "section"}
    ).json()
    assert {r["origin"] for r in only_section["outgoing"]} == {"section"}

    incoming = api.get("/api/documents/PR-SGG-101/references").json()["incoming"]
    assert [(r["code"], r["origin"]) for r in incoming] == [("PR-SGG-000", "textual")]

    detail = api.get("/api/documents/PR-SGG-000").json()
    assert (detail["outgoing_count"], detail["textual_outgoing_count"]) == (1, 3)


def test_api_graph_impact_and_exports(api: TestClient) -> None:
    graph = api.get("/api/graph", params={"code": "PR-SGG-000", "depth": 1}).json()
    origins = {edge["target"]: edge["origin"] for edge in graph["edges"]}
    assert origins["A/ES-SGC-001"] == "both"  # declarado y además mencionado
    assert origins["A/PR-SGG-101"] == "textual"

    impact = api.get("/api/documents/PR-SGG-101/impact").json()
    assert [(i["code"], i["via_textual"]) for i in impact["direct"]] == [("PR-SGG-000", True)]
    section_only = api.get("/api/documents/PR-SGG-101/impact", params={"origins": "section"}).json()
    assert section_only["direct"] == []

    full = api.get("/api/graph/full").json()
    assert {e["origin"] for e in full["edges"]} >= {"both", "textual"}

    csv_response = api.get("/api/references/textual.csv", params={"norma": "A"})
    assert csv_response.status_code == 200
    assert "PR-SGG-101" in csv_response.text and "declarado_en_referencias" in csv_response.text

    citations = api.get("/api/standards", params={"standard": "iso 9001", "clause": "7.5"}).json()
    assert [(c["code"], c["clause"]) for c in citations] == [("PR-SGG-000", "7.5.3")]
    external = api.get("/api/documents/PR-SGG-000/external-references").json()
    assert external[0]["standard"] == "ISO 9001"

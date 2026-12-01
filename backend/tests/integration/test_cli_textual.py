"""Comandos de catálogo, referencias textuales y lista maestra."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from app.cli import app
from tests.fixtures.builders import Line, build_pdf, heading, ref

runner = CliRunner()


@pytest.fixture
def env(tmp_path: Path, db_url: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    docs = tmp_path / "documents"
    (docs / "A").mkdir(parents=True)
    monkeypatch.setenv("ISO_DATABASE_URL", db_url)
    monkeypatch.setenv("ISO_DOCUMENTS_DIR", str(docs))
    assert runner.invoke(app, ["db", "init"]).exit_code == 0
    build_pdf(
        docs / "A" / "PR-SGG-000-01 Control.pdf",
        [
            [
                heading("4 REFERENCIAS"),
                ref("ES-SGC-001"),
                heading("5 DESCRIPCIÓN"),
                Line("Según el Procedimiento de Gestión del Personal se asignan."),
            ]
        ],
    )
    build_pdf(
        docs / "A" / "PR-SGG-101-02 Procedimiento de Gestión del Personal.pdf",
        [[heading("4 REFERENCIAS"), heading("5 HISTORIAL")]],
    )
    build_pdf(
        docs / "A" / "LC-SGSA-915-02 Listado.pdf",
        [[heading("1 LISTADO"), Line("PR-SGG-000 Control 01"), Line("PR-SGG-777 Otro 01")]],
    )
    return docs


def invoke(*args: str) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def test_ingest_reports_catalog_and_textual_references(env: Path, tmp_path: Path) -> None:
    output = invoke("ingest")

    assert "catálogo: 1 norma(s)" in output
    assert "referencias textuales: escaneados 3" in output
    assert (tmp_path / "catalog" / "A.csv").is_file()


def test_obtener_catalogo(env: Path, tmp_path: Path) -> None:
    invoke("ingest")
    (tmp_path / "catalog" / "A.csv").unlink()

    output = invoke("obtener-catalogo", "--norma", "A")

    assert "entradas    3" in output
    assert "PR-SGG-101" in (tmp_path / "catalog" / "A.csv").read_text("utf-8-sig")
    result = runner.invoke(app, ["obtener-catalogo", "--norma", "Z"])
    assert result.exit_code == 2


def test_escanear_and_export_textual_references(env: Path, tmp_path: Path) -> None:
    invoke("ingest")
    output = invoke("escanear-textuales")
    assert "escaneados 0" in output and "sin cambios 3" in output
    assert "escaneados 3" in invoke("escanear-textuales", "--all")

    target = tmp_path / "textuales.csv"
    invoke("referencias-textuales", "--norma", "A", "-o", str(target))
    text = target.read_text("utf-8-sig")
    assert "PR-SGG-101" in text and "segun" in text


def test_validar_lista_maestra(env: Path) -> None:
    invoke("ingest")

    output = invoke("validar-lista-maestra", "--code", "LC-SGSA-915")

    assert "falta       PR-SGG-777" in output
    assert "no listado  PR-SGG-101" in output
    as_json = invoke("validar-lista-maestra", "--code", "LC-SGSA-915", "--format", "json")
    assert '"code": "PR-SGG-777"' in as_json
    assert runner.invoke(app, ["validar-lista-maestra"]).exit_code == 2

"""Catálogo CSV por norma y lista maestra (sin base: documentos en memoria)."""

from datetime import UTC, datetime
from pathlib import Path

import openpyxl
import pytest

from app.ingestion.config import TextualConfig
from app.models import Document
from app.services.catalog_file import (
    CatalogEntry,
    EntryState,
    NormaCatalog,
    catalog_path,
    load_catalog,
    merge,
    read_catalog,
    read_exclusions,
    write_catalog,
)
from app.services.master_list import MasterListError, read_master_list, validate_master_list


def doc(code: str, title: str | None, *, active: bool = True) -> Document:
    return Document(
        norma="A",
        code=code,
        title=title,
        is_active=active,
        last_processed_at=datetime(2026, 11, 30, 14, 2, tzinfo=UTC),
    )


def test_read_accepts_bom_three_columns_comments_and_reports_bad_rows(tmp_path: Path) -> None:
    path = tmp_path / "A.csv"
    path.write_bytes(
        "﻿# comentario\ncodigo;nombre;ultimo_procesamiento\n"
        "PR-SGG-000;Control de Documentos;2026-11-30 14:02\n"
        "\n"
        "no-es-codigo;Algo;\n"
        "pr-sgg-000;Repetido;\n".encode()
    )
    catalog = read_catalog(path)

    assert catalog.norma == "A"
    assert list(catalog.entries) == ["PR-SGG-000"]
    assert catalog.entries["PR-SGG-000"].state is EntryState.ACTIVE
    assert len(catalog.problems) == 2


def test_read_without_header_and_with_comma(tmp_path: Path) -> None:
    path = tmp_path / "B.csv"
    path.write_text("PR-SGG-101,Personal,MC|Gente,2026-01-01,manual\n", encoding="utf-8")
    entry = read_catalog(path).entries["PR-SGG-101"]

    assert (entry.name, entry.aliases, entry.state) == (
        "Personal",
        ("MC", "Gente"),
        EntryState.MANUAL,
    )


def test_merge_file_wins_and_tracks_changes(tmp_path: Path) -> None:
    existing = NormaCatalog(
        "A",
        {
            "PR-SGG-000": CatalogEntry("PR-SGG-000", "Nombre editado", ("CD",), "viejo"),
            "PR-SGG-500": CatalogEntry("PR-SGG-500", "Purgado", (), "x"),
            "EX-TER-001": CatalogEntry("EX-TER-001", "Externo", (), "", EntryState.MANUAL),
        },
    )
    documents = [
        doc("PR-SGG-000", "Control de Documentos"),
        doc("PR-SGG-101", "Personal"),
        doc("PR-SGG-200", "De baja", active=False),
    ]
    merged, changes = merge(existing, documents, tmp_path / "A.csv")

    edited = merged.entries["PR-SGG-000"]
    assert (edited.name, edited.aliases) == ("Nombre editado", ("CD",))  # gana el archivo
    assert edited.last_processed != "viejo"  # la fecha sí se actualiza
    assert changes.added == ["PR-SGG-101"]
    assert "PR-SGG-200" not in merged.entries  # de baja y nunca catalogado
    assert merged.entries["PR-SGG-500"].state is EntryState.RETIRED  # purgado de la base
    assert merged.entries["EX-TER-001"].state is EntryState.MANUAL
    assert changes.name_differs == {"PR-SGG-000": ("Nombre editado", "Control de Documentos")}
    assert list(merged.entries) == sorted(merged.entries)


def test_write_is_excel_friendly_and_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "A.csv"
    catalog = NormaCatalog(
        "A", {"PR-SGG-000": CatalogEntry("PR-SGG-000", "Control; con punto y coma", ("CD",))}
    )
    write_catalog(path, catalog)

    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw
    assert read_catalog(path).entries["PR-SGG-000"].name == "Control; con punto y coma"
    assert not list(tmp_path.glob(".catalogo-*"))  # sin temporales


def test_catalog_path_rejects_separators(tmp_path: Path) -> None:
    assert catalog_path(tmp_path, "ISO 9001") == tmp_path / "ISO 9001.csv"
    with pytest.raises(ValueError):
        catalog_path(tmp_path, "../fuera")


def test_load_catalog_fingerprint_ignores_dates(tmp_path: Path) -> None:
    entry = CatalogEntry("PR-SGG-000", "Control de Documentos", (), "2026-01-01 10:00")
    write_catalog(tmp_path / "A.csv", NormaCatalog("A", {"PR-SGG-000": entry}))
    first = load_catalog(tmp_path, TextualConfig(), "x")

    entry.last_processed = "2026-12-01 10:00"
    write_catalog(tmp_path / "A.csv", NormaCatalog("A", {"PR-SGG-000": entry}))
    assert load_catalog(tmp_path, TextualConfig(), "x").fingerprint == first.fingerprint

    (tmp_path / "exclusiones.txt").write_text("# nada\nPolítica\n", encoding="utf-8")
    assert read_exclusions(tmp_path) == ["Política"]
    assert load_catalog(tmp_path, TextualConfig(), "x").fingerprint != first.fingerprint

    entry.state = EntryState.RETIRED
    write_catalog(tmp_path / "A.csv", NormaCatalog("A", {"PR-SGG-000": entry}))
    assert load_catalog(tmp_path, TextualConfig(), "x").rows == []


# ----------------------------------------------------------------------------- lista maestra


def test_master_list_from_xlsx(tmp_path: Path) -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["Código", "Nombre", "Versión"])
    sheet.append(["PR-SGG-000", "Control de Documentos", "01"])
    sheet.append(["[PR-SGG-101-02]", "Personal", "02"])
    sheet.append(["Total", None, None])
    path = tmp_path / "LC-SGSA-915-02 Lista.xlsx"
    workbook.save(path)

    entries = read_master_list(path)

    assert [(e.code, e.text) for e in entries] == [
        ("PR-SGG-000", "Control de Documentos 01"),
        ("PR-SGG-101", "Personal 02"),
    ]


def test_master_list_rejects_binary_xls(tmp_path: Path) -> None:
    path = tmp_path / "lista.xls"
    path.write_bytes(b"\xd0\xcf\x11\xe0")
    with pytest.raises(MasterListError, match="XLSX"):
        read_master_list(path)


def test_validate_master_list(tmp_path: Path) -> None:
    write_catalog(
        tmp_path / "A.csv",
        NormaCatalog(
            "A",
            {
                "PR-SGG-000": CatalogEntry("PR-SGG-000", "Control de Documentos"),
                "PR-SGG-101": CatalogEntry("PR-SGG-101", "Personal"),
                "PR-SGG-200": CatalogEntry("PR-SGG-200", "De baja", state=EntryState.RETIRED),
            },
        ),
    )
    from app.services.master_list import MasterEntry

    result = validate_master_list(
        [
            MasterEntry("PR-SGG-000", "Control de Documentos 01 2026-01-01"),
            MasterEntry("PR-SGG-999", "Nuevo"),
        ],
        tmp_path,
        "A",
        source="A/lista.pdf",
    )

    assert [e.code for e in result.missing] == ["PR-SGG-999"]
    assert result.unlisted == [("PR-SGG-101", "Personal")]  # la baja no se exige
    assert result.mismatched == []  # el nombre contenido con versión y fecha es el mismo
    assert {i.type for i in result.issues()} == {
        "master_list_missing_document",
        "master_list_unlisted_document",
    }

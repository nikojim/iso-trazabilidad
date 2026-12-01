"""Detector de referencias textuales (módulo puro, sin base)."""

from pathlib import Path

import docx
import pytest
from docx.enum.text import WD_BREAK
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from app.ingestion.config import TextualConfig, load_textual_config
from app.ingestion.readers.docx import read_docx
from app.ingestion.sections import SectionOutcome, SectionState
from app.ingestion.textual import (
    CatalogIndex,
    CatalogRow,
    SourceInfo,
    TextualResult,
    body_blocks,
    find_textual_references,
    standard_matches_norma,
)
from app.ingestion.types import BlockKind, DocumentContent, SectionSpan, TextBlock
from app.models import Confidence, FileFormat, MatchKind

SOURCE = SourceInfo("A", "PR-SGG-000", "Control de Documentos y Registros")
ROWS = [
    CatalogRow("A", "PR-SGG-000", "Control de Documentos y Registros"),
    CatalogRow("A", "PR-SGG-101", "Procedimiento de Gestión del Personal"),
    CatalogRow("A", "ES-SGC-001", "Política de la Calidad", ("MC", "Manual de Calidad")),
    CatalogRow("A", "PR-SGG-200", "Procedimiento de Compra de Insumos"),
    CatalogRow("A", "PR-SGG-300", "Compras"),
    CatalogRow("A", "PR-SGG-301", "Procedimiento de Gestión"),
    CatalogRow("B", "PR-SGG-101", "Procedimiento de Gestión del Personal"),
]


def line(text: str, page: int = 1, *, bold: bool = False) -> TextBlock:
    return TextBlock(text, text, BlockKind.LINE, page=page, is_bold=bold, font_size=10.0)


def detect(
    *texts: str | TextBlock, rows: list[CatalogRow] = ROWS, **index_kwargs: object
) -> TextualResult:
    blocks = [t if isinstance(t, TextBlock) else line(t) for t in texts]
    index = CatalogIndex.from_rows(rows, **index_kwargs)  # type: ignore[arg-type]
    return find_textual_references(blocks, index, SOURCE)


def occurrences(result: TextualResult) -> dict[str, list]:  # type: ignore[type-arg]
    return {hit.code: hit.occurrences for hit in result.hits}


def test_code_with_and_without_brackets() -> None:
    found = occurrences(detect("Ver [PR-SGG-200] y también PR-SGG-101 en el anexo."))

    assert found["PR-SGG-200"][0].matched_by is MatchKind.CODE
    assert found["PR-SGG-101"][0].raw_text == "PR-SGG-101"
    assert found["PR-SGG-200"][0].confidence is Confidence.HIGH


def test_unknown_code_is_kept_for_later_resolution() -> None:
    assert "PR-XYZ-999" in occurrences(detect("Ver el PR-XYZ-999 cuando exista."))


def test_name_ignores_accents_and_case() -> None:
    found = occurrences(detect("se aplica el PROCEDIMIENTO DE GESTION DEL PERSONAL vigente"))

    (occurrence,) = found["PR-SGG-101"]
    assert occurrence.matched_by is MatchKind.NAME
    assert occurrence.confidence is Confidence.MEDIUM  # sin frase disparadora


def test_name_prefers_the_source_norma() -> None:
    # El mismo nombre existe en A y en B: se toma el de la norma del documento (A).
    result = detect("Aplica el Procedimiento de Gestión del Personal.")
    assert [hit.code for hit in result.hits] == ["PR-SGG-101"]
    assert result.issues == []


def test_same_name_twice_in_the_same_norma_is_ambiguous() -> None:
    rows = [*ROWS, CatalogRow("A", "PR-SGG-999", "Procedimiento de Compra de Insumos")]
    result = detect("Según el Procedimiento de Compra de Insumos.", rows=rows)

    assert result.hits == []
    assert [issue.type for issue in result.issues] == ["ambiguous_title_reference"]


def test_name_split_across_two_pdf_lines() -> None:
    found = occurrences(
        detect(line("Al modificar esta sección también se debería modificar el Procedimiento"),
               line("de Gestión del Personal en la página siguiente."))
    )  # fmt: skip

    (occurrence,) = found["PR-SGG-101"]
    assert occurrence.trigger == "modificar"
    assert occurrence.confidence is Confidence.HIGH


def test_longest_name_wins() -> None:
    found = occurrences(detect("El Procedimiento de Gestión del Personal define los perfiles."))

    assert set(found) == {"PR-SGG-101"}  # no también «Procedimiento de Gestión»


def test_short_names_are_not_searched_and_reported() -> None:
    result = detect("Las Compras se registran.")

    assert result.hits == []
    index = CatalogIndex.from_rows(ROWS)
    assert index.issues[0].type == "catalog_name_too_short"
    assert "Compras" in index.issues[0].details["names"]


def test_short_alias_is_case_sensitive() -> None:
    assert "ES-SGC-001" in occurrences(detect("El MC define la política."))
    assert "ES-SGC-001" not in occurrences(detect("Se envía por mc o correo."))


def test_long_alias() -> None:
    (occurrence,) = occurrences(detect("Consultar el manual de calidad."))["ES-SGC-001"]
    assert occurrence.matched_by is MatchKind.ALIAS


def test_exclusions() -> None:
    text = "Aplica el Procedimiento de Gestión vigente."
    assert "PR-SGG-301" in occurrences(detect(text))
    assert detect(text, exclusions=["procedimiento de gestion"]).hits == []


def test_code_and_name_together_are_one_mention() -> None:
    (occurrence,) = occurrences(detect("Ver [PR-SGG-101] Procedimiento de Gestión del Personal."))[
        "PR-SGG-101"
    ]

    assert occurrence.matched_by is MatchKind.CODE_AND_NAME


def test_fuzzy_name_is_low_confidence() -> None:
    (occurrence,) = occurrences(detect("Usar el Procedimento de Compra de Insumo."))["PR-SGG-200"]
    assert occurrence.matched_by is MatchKind.FUZZY_NAME
    assert occurrence.confidence is Confidence.LOW

    (triggered,) = occurrences(detect("Según el Procedimento de Compra de Insumo."))["PR-SGG-200"]
    assert triggered.confidence is Confidence.MEDIUM


def test_trigger_only_within_the_same_sentence() -> None:
    (occurrence,) = occurrences(
        detect("Hay que revisar todo. El Procedimiento de Gestión del Personal aplica.")
    )["PR-SGG-101"]
    assert occurrence.trigger is None


def test_target_section_before_and_after() -> None:
    found = occurrences(
        detect("Ver punto 5.2 del [PR-SGG-200].", "Según PR-SGG-101, sección 4.1, se asignan.")
    )
    assert found["PR-SGG-200"][0].target_section == "5.2"
    assert found["PR-SGG-101"][0].target_section == "4.1"


def test_self_reference_is_ignored() -> None:
    result = detect("Este Control de Documentos y Registros (PR-SGG-000) aplica a todos.")
    assert result.hits == []


def test_section_heading_and_page() -> None:
    found = occurrences(
        detect(
            line("5 DESCRIPCIÓN", page=7, bold=True),
            line("Aplica el Procedimiento de Gestión del Personal.", page=7),
        )
    )
    (occurrence,) = found["PR-SGG-101"]
    assert (occurrence.page_number, occurrence.section_heading) == (7, "5 DESCRIPCIÓN")


def test_external_standard_with_clause() -> None:
    result = detect(
        "Conforme a ISO 9001:2015, cláusula 7.5.3.",
        "Ver el apartado 8.1 de la ISO/IEC 27001 y la ISO 14001.",
    )
    found = [(e.standard, e.year, e.clause) for e in result.externals]
    assert found == [
        ("ISO 9001", "2015", "7.5.3"),
        ("ISO/IEC 27001", None, "8.1"),
        ("ISO 14001", None, None),
    ]
    assert standard_matches_norma("ISO 9001", "SGC ISO 9001")
    assert not standard_matches_norma("ISO 9001", "ISO 90010")


def test_body_blocks_exclude_the_section_and_ambiguous_sections() -> None:
    blocks = [line("antes"), line("4 REFERENCIAS"), line("[PR-SGG-101]"), line("después")]
    content = DocumentContent(FileFormat.PDF, blocks)
    found = SectionOutcome(SectionState.FOUND, SectionSpan(1, 1, 1, 3, "historial"))

    assert [b.text for b in body_blocks(content, found) or []] == ["antes", "después"]
    assert body_blocks(content, SectionOutcome(SectionState.AMBIGUOUS)) is None
    assert len(body_blocks(content, SectionOutcome(SectionState.NOT_FOUND)) or []) == 4


def test_load_textual_config(tmp_path: Path) -> None:
    path = tmp_path / "extraction.toml"
    path.write_text(
        '[textual]\ntrigger_phrases = ["Según", "véase"]\nfuzzy_threshold = 0.9\n',
        encoding="utf-8",
    )
    config = load_textual_config(path)

    assert config.trigger_phrases == ("segun", "vease")
    assert config.fuzzy_threshold == 0.9
    assert load_textual_config(None) == TextualConfig()


# ----------------------------------------------------------------------------- página en DOCX


def _rendered_break(paragraph: docx.text.paragraph.Paragraph) -> None:
    run = paragraph.runs[0]._r
    run.insert(0, parse_xml(f"<w:lastRenderedPageBreak {nsdecls('w')}/>"))


def test_docx_pages_from_rendered_breaks(tmp_path: Path) -> None:
    document = docx.Document()
    document.add_paragraph("Página uno")
    second = document.add_paragraph("Página dos")
    _rendered_break(second)
    document.add_paragraph("Sigue en la dos")
    hard = document.add_paragraph("Termina la dos")
    hard.runs[0].add_break(WD_BREAK.PAGE)
    after_hard = document.add_paragraph("Página tres")
    _rendered_break(after_hard)  # Word marcó el mismo salto: cuenta una vez
    path = tmp_path / "paginas.docx"
    document.save(str(path))

    blocks = read_docx(path).blocks

    assert [(b.text, b.page, b.page_estimated) for b in blocks] == [
        ("Página uno", 1, True),
        ("Página dos", 2, True),
        ("Sigue en la dos", 2, True),
        ("Termina la dos", 2, True),
        ("Página tres", 3, True),
    ]


def test_docx_pages_from_manual_breaks_only(tmp_path: Path) -> None:
    document = docx.Document()
    first = document.add_paragraph("Uno")
    first.runs[0].add_break(WD_BREAK.PAGE)
    document.add_paragraph("Dos")
    path = tmp_path / "manual.docx"
    document.save(str(path))

    assert [(b.page, b.page_estimated) for b in read_docx(path).blocks] == [(1, True), (2, True)]


def test_docx_without_page_marks_has_no_page(tmp_path: Path) -> None:
    document = docx.Document()
    document.add_paragraph("Uno")
    document.add_paragraph("Dos")
    path = tmp_path / "sin-marcas.docx"
    document.save(str(path))

    assert [(b.page, b.page_estimated) for b in read_docx(path).blocks] == [
        (None, False),
        (None, False),
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [("ver el MC", True), ("MCA no", False), ("el-MC-", False)],
)
def test_short_alias_word_boundaries(text: str, expected: bool) -> None:
    assert ("ES-SGC-001" in occurrences(detect(text))) is expected

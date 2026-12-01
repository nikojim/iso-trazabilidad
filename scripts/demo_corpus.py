"""Genera un corpus sintético de dos normas para una pasada de prueba manual.

Reutiliza los generadores de las pruebas (``backend/tests/fixtures/builders.py``), así que no
hace falta ningún documento real. Es el mismo corpus que la prueba de extremo a extremo:

- ``Calidad``: manual MC-SGG-435 (PDF), estándar con la sección vacía, listado sin sección
  REFERENCIAS, procedimiento en Word que cita al manual y una planilla XLSX.
- ``Servicios``: una política que cita al manual, al estándar y a la planilla de Calidad.
- Un PDF suelto en la raíz (se informa y no se procesa).

Uso: ``uv run python scripts/demo_corpus.py data/demo/documents``
"""

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from tests.fixtures.builders import (  # noqa: E402
    MANUAL_HEADER,
    Heading,
    Line,
    Para,
    build_docx,
    build_pdf,
    build_xlsx,
    heading,
    manual_pages,
    ref,
)


def write_pdf(path: Path, pages: list[list[Line]], **kwargs: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    build_pdf(path, pages, **kwargs)  # type: ignore[arg-type]


def write_procedure(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    build_docx(
        path,
        [
            Para("Referencia/Versión : PR-SGG-101/02"),
            Heading("OBJETIVO"),
            Para("Gestionar el personal."),
            Heading("REFERENCIAS"),
            Para("[MC-SGG-435]\tManual de los Sistemas de Gestión"),
            Heading("HISTORIAL"),
            Para("02 Versión inicial"),
        ],
    )


def build_corpus(root: Path) -> None:
    calidad, servicios = root / "Calidad", root / "Servicios"
    write_pdf(calidad / "MC-SGG-435-23 Manual.pdf", manual_pages(), header=MANUAL_HEADER)
    write_pdf(
        calidad / "ES-SGC-001-01 Calidad.pdf",
        [[heading("4 REFERENCIAS"), heading("5 HISTORIAL"), Line("01 Versión inicial")]],
    )
    write_pdf(
        calidad / "Listados" / "LC-SGC-500-01 Listado.pdf",
        [[heading("1 HISTORIAL"), heading("2 LISTADO"), Line("PO-SGS-400 Política")]],
    )
    write_procedure(calidad / "Procedimientos" / "PR-SGG-101-02 Personal.docx")
    build_xlsx(calidad / "Registros" / "RG-SGC-010-01 Registro.xlsx")
    write_pdf(
        servicios / "PO-SGS-615-01 Politica.pdf",
        [
            [
                heading("4 REFERENCIAS"),
                ref("MC-SGG-435"),
                ref("ES-SGC-001"),
                ref("RG-SGC-010"),
                heading("5 HISTORIAL"),
            ]
        ],
    )
    write_pdf(root / "suelto.pdf", [[heading("4 REFERENCIAS"), heading("5 HISTORIAL")]])


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("Uso: python scripts/demo_corpus.py CARPETA_DESTINO")
    root = Path(sys.argv[1])
    if root.exists():
        shutil.rmtree(root)
    build_corpus(root)
    files = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    print(f"Corpus de prueba en {root}: {len(files)} archivos")
    for name in files:
        print(f"  {name}")


if __name__ == "__main__":
    main()

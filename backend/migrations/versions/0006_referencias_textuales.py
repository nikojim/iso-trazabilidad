"""Referencias textuales y citas a normas externas.

- ``document_references.origin`` (``section`` | ``textual``) y ``confidence``; la unicidad
  pasa a ``(source_document_id, target_code, origin)``.
- ``reference_occurrences``: página estimada (DOCX), forma de la coincidencia, confianza,
  frase disparadora, encabezado donde aparece y sección citada del destino.
- Tabla ``external_references`` (ISO 9001:2015 §7.5.3 y similares).
- ``documents``: huella, hash y fecha del último escaneo textual.
- ``ingestion_runs``: contadores de referencias textuales y externas; modos ``textual`` y
  ``validation``.

Las referencias existentes quedan como ``section``.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONFIDENCE = ("alta", "media", "baja")
_MODES = ("full", "incremental", "single")
# Corridas de solo escaneo textual y de validación contra la lista maestra.
_NEW_MODES = ("textual", "validation")
_RUN_COUNTERS = (
    "textual_scanned_count",
    "textual_references_count",
    "textual_occurrences_count",
    "external_references_count",
)


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, create_constraint=True, length=32)


def upgrade() -> None:
    with op.batch_alter_table("document_references") as batch:
        batch.add_column(
            sa.Column(
                "origin",
                _enum("origin", "section", "textual"),
                server_default="section",
                nullable=False,
            )
        )
        batch.add_column(sa.Column("confidence", _enum("confidence", *_CONFIDENCE), nullable=True))
        batch.drop_constraint("uq_document_references_source_document_id_target_code", "unique")
        batch.create_unique_constraint(
            "uq_document_references_source_document_id_target_code_origin",
            ["source_document_id", "target_code", "origin"],
        )
        batch.create_index("ix_document_references_origin", ["origin"])

    with op.batch_alter_table("reference_occurrences") as batch:
        batch.add_column(
            sa.Column("page_estimated", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        batch.add_column(sa.Column("matched_by", sa.String(32), nullable=True))
        batch.add_column(
            sa.Column("confidence", _enum("occurrence_confidence", *_CONFIDENCE), nullable=True)
        )
        batch.add_column(sa.Column("trigger", sa.String(64), nullable=True))
        batch.add_column(sa.Column("section_heading", sa.String(200), nullable=True))
        batch.add_column(sa.Column("target_section", sa.String(32), nullable=True))

    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("textual_fingerprint", sa.String(64), nullable=True))
        batch.add_column(sa.Column("textual_sha256", sa.String(64), nullable=True))
        batch.add_column(sa.Column("textual_scanned_at", sa.DateTime(timezone=True), nullable=True))

    with op.batch_alter_table("ingestion_runs") as batch:
        for name in _RUN_COUNTERS:
            batch.add_column(sa.Column(name, sa.Integer(), server_default="0", nullable=False))
        batch.alter_column(
            "mode",
            existing_type=_enum("mode", *_MODES),
            type_=_enum("mode", *_MODES, *_NEW_MODES),
            existing_nullable=False,
        )

    op.create_table(
        "external_references",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("standard", sa.String(64), nullable=False),
        sa.Column("year", sa.String(8), nullable=True),
        sa.Column("clause", sa.String(32), nullable=True),
        sa.Column("norma_link", sa.String(255), nullable=True),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("page_estimated", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("paragraph_index", sa.Integer(), nullable=True),
        sa.Column("raw_text", sa.String(200), nullable=False),
        sa.Column("evidence_excerpt", sa.Text(), nullable=True),
        sa.Column("section_heading", sa.String(200), nullable=True),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_external_references_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_external_references")),
    )
    with op.batch_alter_table("external_references") as batch:
        batch.create_index("ix_external_references_document_id", ["document_id"])
        batch.create_index("ix_external_references_standard", ["standard"])
        batch.create_index("ix_external_references_clause", ["clause"])


def downgrade() -> None:
    bind = op.get_bind()
    textual = bind.execute(
        sa.text("SELECT COUNT(*) FROM document_references WHERE origin = 'textual'")
    ).scalar()
    external = bind.execute(sa.text("SELECT COUNT(*) FROM external_references")).scalar()
    if textual or external:
        raise RuntimeError(
            "Hay referencias textuales o externas en la base: borrarlas antes de volver a la"
            " revisión 0005"
        )

    op.drop_table("external_references")

    bind.execute(sa.text("DELETE FROM ingestion_runs WHERE mode IN ('textual', 'validation')"))
    with op.batch_alter_table("ingestion_runs") as batch:
        for name in _RUN_COUNTERS:
            batch.drop_column(name)
        batch.alter_column(
            "mode",
            existing_type=_enum("mode", *_MODES, *_NEW_MODES),
            type_=_enum("mode", *_MODES),
            existing_nullable=False,
        )

    with op.batch_alter_table("documents") as batch:
        batch.drop_column("textual_scanned_at")
        batch.drop_column("textual_sha256")
        batch.drop_column("textual_fingerprint")

    with op.batch_alter_table("reference_occurrences") as batch:
        batch.drop_constraint(op.f("ck_reference_occurrences_occurrence_confidence"), "check")
        for name in (
            "target_section",
            "section_heading",
            "trigger",
            "confidence",
            "matched_by",
            "page_estimated",
        ):
            batch.drop_column(name)

    with op.batch_alter_table("document_references") as batch:
        batch.drop_index("ix_document_references_origin")
        batch.drop_constraint(
            "uq_document_references_source_document_id_target_code_origin", "unique"
        )
        batch.create_unique_constraint(
            "uq_document_references_source_document_id_target_code",
            ["source_document_id", "target_code"],
        )
        batch.drop_constraint(op.f("ck_document_references_confidence"), "check")
        batch.drop_constraint(op.f("ck_document_references_origin"), "check")
        batch.drop_column("confidence")
        batch.drop_column("origin")

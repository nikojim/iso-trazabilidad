"""Modelos ORM. Importar este paquete registra todas las tablas en ``Base.metadata``."""

from app.models.base import Base
from app.models.document import Document
from app.models.enums import (
    CodeSource,
    Confidence,
    ExtractionStatus,
    FileFormat,
    MatchKind,
    ReferenceOrigin,
    RunMode,
    RunStatus,
    Severity,
)
from app.models.ingestion import IngestionRun, QualityIssue
from app.models.meta import Meta
from app.models.reference import DocumentReference, ExternalReference, ReferenceOccurrence

__all__ = [
    "Base",
    "CodeSource",
    "Confidence",
    "Document",
    "DocumentReference",
    "ExternalReference",
    "ExtractionStatus",
    "FileFormat",
    "IngestionRun",
    "MatchKind",
    "Meta",
    "QualityIssue",
    "ReferenceOccurrence",
    "ReferenceOrigin",
    "RunMode",
    "RunStatus",
    "Severity",
]

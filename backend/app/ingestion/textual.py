"""Referencias textuales: menciones a otros documentos en el cuerpo del texto.

Una referencia textual es cualquier párrafo fuera de REFERENCIAS que nombra a otro documento
por su código, por su nombre del catálogo, por un alias o por un nombre parecido («al
modificar esta sección también se debería modificar el Procedimiento de Compras»). Cada
mención se guarda con su página y una confianza:

- código, o código + nombre en el mismo pasaje: ``alta``;
- nombre exacto o alias: ``media``, ``alta`` si una frase disparadora la precede;
- nombre aproximado: ``baja``, ``media`` si una frase disparadora la precede.

También se reconocen la sección citada del destino («punto 5.2 del PR-SGG-000») y las citas a
normas externas («ISO 9001:2015, cláusula 7.5.3»). Módulo puro: no toca la base.
"""

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from pathlib import Path

from app.ingestion.codes import split_code
from app.ingestion.config import ExtractionConfig, TextualConfig
from app.ingestion.normalize import fold_phrase, fold_text
from app.ingestion.ocr_detect import requires_ocr
from app.ingestion.readers import read_document
from app.ingestion.sections import (
    SectionOutcome,
    SectionState,
    body_font_size,
    classify_heading,
    find_section,
    is_toc_entry,
)
from app.ingestion.types import BlockKind, DocumentContent, Issue, TextBlock
from app.models.enums import SPREADSHEET_FORMATS, Confidence, FileFormat, MatchKind, Severity

BODY_GROUP = "cuerpo"
EVIDENCE_MAX_CHARS = 300
_EVIDENCE_CONTEXT = 140  # caracteres a cada lado de la mención en el extracto
_CODE_NAME_DISTANCE = 120  # código y nombre a esta distancia son una sola mención
_SECTION_LOOKAROUND = 60
_PREFIX = 5  # caracteres de cada palabra que usa el prefiltro de nombres aproximados

_BODY_CODE = re.compile(
    r"(?<![\w-])\[?\s*([A-Z]{2,4}-[A-Z0-9]{2,5}-\d{3,5})\s*\]?(?![\w-])", re.IGNORECASE
)
_SECTION_WORDS = r"(?:secci[oó]n|punto|apartado|numeral|cap[ií]tulo|inciso|§)"
_SECTION_BEFORE = re.compile(
    _SECTION_WORDS + r"\s*(\d+(?:\.\d+)*)\s*(?:,\s*)?(?:del?|de\s+la|en\s+el|en\s+la)?\s*"
    r"(?:\w+\s+){0,3}$",
    re.IGNORECASE,
)
_SECTION_AFTER = re.compile(
    r"^\s*\]?[\s,(]*" + _SECTION_WORDS + r"\s*(\d+(?:\.\d+)*)", re.IGNORECASE
)
_STANDARD = re.compile(
    r"(?<![\w-])(ISO\s*/\s*IEC|ISO|IEC|NCh|UNE(?:-EN)?)\s?(\d{3,5})(?:-(\d{1,3}))?"
    r"(?:\s*:\s*((?:19|20)\d{2}))?(?![\w])",
)
_CLAUSE_WORDS = r"(?:cl[aá]usula|apartado|punto|numeral|requisito|cap[ií]tulo|secci[oó]n|§)"
_CLAUSE_AFTER = re.compile(
    r"^[\s,;(]*(?:en\s+(?:la|el)\s+)?" + _CLAUSE_WORDS + r"\s*(\d+(?:\.\d+)*)"
)
_CLAUSE_BEFORE = re.compile(
    _CLAUSE_WORDS + r"\s*(\d+(?:\.\d+)*)\s*(?:,\s*)?(?:de\s+la|del?|en\s+la)?\s*(?:norma\s+)?$",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"[.;:!?]\s")

Target = tuple[str, str]  # (norma, código)


# ----------------------------------------------------------------------------- catálogo


@dataclass(frozen=True, slots=True)
class CatalogRow:
    """Una entrada del catálogo que se busca en el texto (estado activo o manual)."""

    norma: str
    code: str
    name: str | None
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _FuzzyName:
    key: str
    tokens: tuple[str, ...]
    targets: tuple[Target, ...]
    name: str


@dataclass(slots=True)
class CatalogIndex:
    """Nombres y alias del catálogo listos para buscar en el texto normalizado."""

    names: dict[str, list[Target]] = field(default_factory=dict)  # clave plegada -> destinos
    kinds: dict[str, MatchKind] = field(default_factory=dict)
    display: dict[str, str] = field(default_factory=dict)  # clave -> nombre como está escrito
    short_aliases: dict[str, list[Target]] = field(default_factory=dict)  # sensibles a mayúsculas
    fuzzy: list[_FuzzyName] = field(default_factory=list)
    titles: dict[Target, str] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    _pattern: re.Pattern[str] | None = None
    _short_pattern: re.Pattern[str] | None = None

    @classmethod
    def from_rows(
        cls,
        rows: Iterable[CatalogRow],
        exclusions: Iterable[str] = (),
        config: TextualConfig | None = None,
    ) -> "CatalogIndex":
        config = config or TextualConfig()
        excluded = {fold_phrase(text) for text in exclusions if fold_phrase(text)}
        index = cls()
        short_names: set[str] = set()
        for row in rows:
            target = (row.norma, row.code)
            if row.name:
                index.titles[target] = row.name
                key = fold_phrase(row.name)
                if key in excluded:
                    continue
                if _long_enough(key, config):
                    index._add(key, target, MatchKind.NAME, row.name)
                    if len(key.split()) >= config.fuzzy_min_words:
                        index.fuzzy.append(_FuzzyName(key, tuple(key.split()), (target,), row.name))
                elif key:
                    short_names.add(row.name)
            for alias in row.aliases:
                key = fold_phrase(alias)
                if not key or key in excluded:
                    continue
                if _long_enough(key, config):
                    index._add(key, target, MatchKind.ALIAS, alias)
                else:
                    # Siglas: se buscan tal como se escribieron, como palabra completa.
                    index.short_aliases.setdefault(alias.strip(), []).append(target)
        if short_names:
            index.issues.append(
                Issue(
                    "catalog_name_too_short",
                    Severity.INFO,
                    f"{len(short_names)} nombres del catálogo son demasiado cortos para buscarlos "
                    "en el texto (agregar un alias más largo o una sigla)",
                    {"names": sorted(short_names)[:50]},
                )
            )
        index._merge_fuzzy_targets()
        index._compile()
        return index

    def _add(self, key: str, target: Target, kind: MatchKind, display: str) -> None:
        targets = self.names.setdefault(key, [])
        if target not in targets:
            targets.append(target)
        # Si una clave es nombre de un documento y alias de otro, prevalece el nombre.
        if self.kinds.get(key) is not MatchKind.NAME:
            self.kinds[key] = kind
            self.display[key] = display

    def _merge_fuzzy_targets(self) -> None:
        merged: dict[str, _FuzzyName] = {}
        for item in self.fuzzy:
            known = merged.get(item.key)
            merged[item.key] = (
                item
                if known is None
                else _FuzzyName(item.key, item.tokens, (*known.targets, *item.targets), item.name)
            )
        self.fuzzy = list(merged.values())

    def _compile(self) -> None:
        keys = sorted(self.names, key=len, reverse=True)
        if keys:
            self._pattern = re.compile(
                r"(?<![0-9a-z])(?:" + "|".join(re.escape(k) for k in keys) + r")(?![0-9a-z])"
            )
        shorts = sorted(self.short_aliases, key=len, reverse=True)
        if shorts:
            self._short_pattern = re.compile(
                r"(?<![\w-])(?:" + "|".join(re.escape(a) for a in shorts) + r")(?![\w-])"
            )


def _long_enough(key: str, config: TextualConfig) -> bool:
    return len(key.split()) >= config.min_name_words or len(key) >= config.min_name_chars


# ----------------------------------------------------------------------------- resultado


@dataclass(frozen=True, slots=True)
class SourceInfo:
    norma: str
    code: str
    title: str | None = None


@dataclass(frozen=True, slots=True)
class TextualOccurrence:
    ordinal: int
    raw_text: str
    evidence_excerpt: str
    matched_by: MatchKind
    confidence: Confidence
    page_number: int | None = None
    page_estimated: bool = False
    paragraph_index: int | None = None
    table_index: int | None = None
    row_index: int | None = None
    cell_index: int | None = None
    trigger: str | None = None
    section_heading: str | None = None
    target_section: str | None = None


@dataclass(slots=True)
class TextualHit:
    """Relación textual única hacia ``code`` con todas sus menciones."""

    code: str
    document_type: str
    system_code: str
    title_hint: str | None
    occurrences: list[TextualOccurrence]

    @property
    def confidence(self) -> Confidence:
        return max((o.confidence for o in self.occurrences), key=lambda c: c.rank)


@dataclass(frozen=True, slots=True)
class ExternalCitation:
    standard: str  # "ISO 9001", "ISO/IEC 27001"
    year: str | None
    clause: str | None
    ordinal: int
    raw_text: str
    evidence_excerpt: str
    page_number: int | None = None
    page_estimated: bool = False
    paragraph_index: int | None = None
    section_heading: str | None = None


@dataclass(slots=True)
class TextualResult:
    hits: list[TextualHit] = field(default_factory=list)
    externals: list[ExternalCitation] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)

    @property
    def occurrence_count(self) -> int:
        return sum(len(hit.occurrences) for hit in self.hits)


# ----------------------------------------------------------------------------- cuerpo


@dataclass(slots=True)
class BodyContent:
    """Bloques del cuerpo de un documento, o el motivo por el que no se analiza."""

    blocks: list[TextBlock] | None
    skipped_reason: str | None = None
    all_blocks: list[TextBlock] = field(default_factory=list)


def body_blocks(content: DocumentContent, outcome: SectionOutcome) -> list[TextBlock] | None:
    """Bloques fuera de REFERENCIAS, sin encabezados/pies de página, índice ni cuadros de texto.

    Si la sección es ambigua o su fin es incierto no se puede separar el cuerpo de las
    referencias: ``None`` (CLAUDE.md, regla 8).
    """
    if outcome.state in (SectionState.AMBIGUOUS, SectionState.UNCERTAIN):
        return None
    span = outcome.span
    return [
        block
        for position, block in enumerate(content.blocks)
        if not (span and span.start_block <= position < span.end_block)
        and not block.is_furniture
        and block.kind is not BlockKind.TEXTBOX
        and not is_toc_entry(block)
    ]


def read_body(path: Path, config: ExtractionConfig | None = None) -> BodyContent:
    """Lee el documento y devuelve su cuerpo; ``ReadError`` si el archivo no se puede leer."""
    content = read_document(path)
    if content.file_format in SPREADSHEET_FORMATS:
        return BodyContent(None, "planilla")
    if content.file_format is FileFormat.PDF and requires_ocr(content.pages):
        return BodyContent(None, "requiere_ocr")
    outcome = find_section(content.blocks, config or ExtractionConfig())
    blocks = body_blocks(content, outcome)
    if blocks is None:
        return BodyContent(None, "seccion_ambigua", content.blocks)
    return BodyContent(blocks, None, content.blocks)


# ----------------------------------------------------------------------------- detección


@dataclass(frozen=True, slots=True)
class _Part:
    start: int
    end: int
    block: TextBlock
    heading: str | None


@dataclass(slots=True)
class _Segment:
    """Texto continuo donde se busca: una página de un PDF o un párrafo de un DOCX."""

    text: str = ""
    parts: list[_Part] = field(default_factory=list)

    def part_at(self, position: int) -> _Part:
        for part in self.parts:
            if position < part.end:
                return part
        return self.parts[-1]

    def excerpt(self, start: int, end: int) -> str:
        left = max(0, start - _EVIDENCE_CONTEXT)
        right = min(len(self.text), end + _EVIDENCE_CONTEXT)
        text = self.text[left:right].strip()
        prefix = "…" if left > 0 else ""
        suffix = "…" if right < len(self.text) else ""
        return f"{prefix}{text}{suffix}"[:EVIDENCE_MAX_CHARS]


@dataclass(slots=True)
class _Mention:
    start: int
    end: int
    code: str | None  # None: se decide por el nombre (destinos en targets)
    targets: tuple[Target, ...]
    kind: MatchKind
    raw: str
    name: str | None = None


def find_textual_references(
    blocks: Sequence[TextBlock],
    index: CatalogIndex,
    source: SourceInfo,
    config: TextualConfig | None = None,
) -> TextualResult:
    config = config or TextualConfig()
    result = TextualResult()
    by_code: dict[str, TextualHit] = {}
    ambiguous: dict[str, set[str]] = defaultdict(set)
    ordinal = 0
    external_ordinal = 0
    for segment in _segments(blocks):
        folded, mapping = fold_text(segment.text)
        mentions = _code_mentions(segment) + _name_mentions(segment, folded, mapping, index)
        mentions += _short_alias_mentions(segment, index)
        mentions = _drop_overlaps(mentions)
        mentions += _fuzzy_mentions(segment, folded, mapping, index, mentions, config)
        for mention in _merge_code_and_name(mentions, index):
            code = mention.code or _choose_code(mention.targets, source.norma)
            if code is None:
                ambiguous[mention.raw].update(c for _, c in mention.targets)
                continue
            if code == source.code:
                continue
            ordinal += 1
            occurrence = _occurrence(segment, folded, mapping, mention, ordinal, config)
            hit = by_code.get(code)
            if hit is None:
                document_type, system_code = split_code(code)
                hit = by_code[code] = TextualHit(
                    code, document_type, system_code, mention.name or _title_of(code, index), []
                )
            hit.occurrences.append(occurrence)
        for citation in _external_citations(segment):
            external_ordinal += 1
            result.externals.append(_numbered(citation, external_ordinal))
    result.hits = list(by_code.values())
    result.externals = _dedupe_externals(result.externals)
    for raw, codes in sorted(ambiguous.items()):
        result.issues.append(
            Issue(
                "ambiguous_title_reference",
                Severity.WARNING,
                f"El texto menciona «{raw}», nombre de varios documentos de la misma norma "
                f"({', '.join(sorted(codes))}); no se crea la relación",
                {"text": raw, "codes": sorted(codes)},
            )
        )
    return result


def _segments(blocks: Sequence[TextBlock]) -> list[_Segment]:
    body_size = body_font_size(list(blocks))
    segments: list[_Segment] = []
    heading: str | None = None
    current: _Segment | None = None
    current_page: int | None = None
    for block in blocks:
        if classify_heading(block, body_size) is not None:
            # Un encabezado corta el pasaje; su propio texto también se analiza
            # («ANEXO 1: Procedimiento de Compras»).
            heading = block.text[:200]
            segments.append(_Segment(block.text, [_Part(0, len(block.text), block, heading)]))
            current = None
            continue
        joinable = (
            block.kind is BlockKind.LINE and current is not None and current_page == block.page
        )
        if not joinable:
            current = _Segment()
            segments.append(current)
            current_page = block.page
        assert current is not None
        if current.text:
            current.text += " "
        start = len(current.text)
        current.text += block.text
        current.parts.append(_Part(start, len(current.text), block, heading))
    return segments


def _code_mentions(segment: _Segment) -> list[_Mention]:
    return [
        _Mention(
            match.start(),
            match.end(),
            match.group(1).upper(),
            (),
            MatchKind.CODE,
            match.group(0).strip(),
        )
        for match in _BODY_CODE.finditer(segment.text)
    ]


def _name_mentions(
    segment: _Segment, folded: str, mapping: list[int], index: CatalogIndex
) -> list[_Mention]:
    if index._pattern is None:
        return []
    mentions = []
    for match in index._pattern.finditer(folded):
        start, end = mapping[match.start()], mapping[match.end() - 1] + 1
        key = match.group(0)
        mentions.append(
            _Mention(
                start,
                end,
                None,
                tuple(index.names[key]),
                index.kinds[key],
                segment.text[start:end],
                index.display[key],
            )
        )
    return mentions


def _short_alias_mentions(segment: _Segment, index: CatalogIndex) -> list[_Mention]:
    if index._short_pattern is None:
        return []
    return [
        _Mention(
            match.start(),
            match.end(),
            None,
            tuple(index.short_aliases[match.group(0)]),
            MatchKind.ALIAS,
            match.group(0),
            match.group(0),
        )
        for match in index._short_pattern.finditer(segment.text)
    ]


def _drop_overlaps(mentions: list[_Mention]) -> list[_Mention]:
    """Entre menciones que se pisan queda el código y, si no, la más larga."""
    ordered = sorted(
        mentions, key=lambda m: (m.kind is not MatchKind.CODE, -(m.end - m.start), m.start)
    )
    kept: list[_Mention] = []
    for mention in ordered:
        if all(mention.end <= k.start or mention.start >= k.end for k in kept):
            kept.append(mention)
    return sorted(kept, key=lambda m: m.start)


def _fuzzy_mentions(
    segment: _Segment,
    folded: str,
    mapping: list[int],
    index: CatalogIndex,
    exact: list[_Mention],
    config: TextualConfig,
) -> list[_Mention]:
    if not index.fuzzy or not folded:
        return []
    words = [(m.start(), m.end(), m.group(0)) for m in re.finditer(r"[0-9a-z]+", folded)]
    # Prefiltro tolerante a errores de tipeo: se comparan los primeros caracteres de cada palabra.
    prefixes = {w[:_PREFIX] for _, _, w in words}
    taken = [(m.start, m.end) for m in exact]
    found: list[_Mention] = []
    for candidate in index.fuzzy:
        wanted = set(candidate.tokens)
        shared = sum(1 for token in wanted if token[:_PREFIX] in prefixes)
        if shared / len(wanted) < config.fuzzy_token_overlap:
            continue
        best: tuple[float, int, int] | None = None
        size = len(candidate.tokens)
        for width in (size - 1, size, size + 1):
            if width < 2:
                continue
            for i in range(0, len(words) - width + 1):
                window = " ".join(w for _, _, w in words[i : i + width])
                ratio = SequenceMatcher(None, candidate.key, window).ratio()
                if ratio >= config.fuzzy_threshold and (best is None or ratio > best[0]):
                    best = (ratio, words[i][0], words[i + width - 1][1])
        if best is None:
            continue
        start, end = mapping[best[1]], mapping[best[2] - 1] + 1
        if any(start < e and end > s for s, e in taken):
            continue
        taken.append((start, end))
        found.append(
            _Mention(
                start,
                end,
                None,
                candidate.targets,
                MatchKind.FUZZY_NAME,
                segment.text[start:end],
                candidate.name,
            )
        )
    return found


def _merge_code_and_name(mentions: list[_Mention], index: CatalogIndex) -> list[_Mention]:
    """El código y el nombre del mismo documento, cerca uno del otro, son una sola mención."""
    mentions = sorted(mentions, key=lambda m: m.start)
    used: set[int] = set()
    merged: list[_Mention] = []
    for i, mention in enumerate(mentions):
        if i in used:
            continue
        if mention.kind is MatchKind.CODE:
            for j, other in enumerate(mentions):
                if j in used or j == i or other.kind is MatchKind.CODE:
                    continue
                close = (
                    abs(other.start - mention.end) <= _CODE_NAME_DISTANCE
                    or abs(mention.start - other.end) <= _CODE_NAME_DISTANCE
                )
                if close and any(code == mention.code for _, code in other.targets):
                    used.add(j)
                    mention = _Mention(
                        mention.start,
                        mention.end,
                        mention.code,
                        (),
                        MatchKind.CODE_AND_NAME,
                        mention.raw,
                        other.name,
                    )
                    break
        used.add(i)
        merged.append(mention)
    return merged


def _choose_code(targets: Sequence[Target], source_norma: str) -> str | None:
    """Destino de una mención por nombre: el de la propia norma (CLAUDE.md, regla 11)."""
    same_norma = {code for norma, code in targets if norma == source_norma}
    if len(same_norma) == 1:
        return same_norma.pop()
    if same_norma:
        return None  # dos documentos de la misma norma con el mismo nombre
    codes = {code for _, code in targets}
    return codes.pop() if len(codes) == 1 else None


def _title_of(code: str, index: CatalogIndex) -> str | None:
    return next((title for (_, c), title in index.titles.items() if c == code), None)


def _occurrence(
    segment: _Segment,
    folded: str,
    mapping: list[int],
    mention: _Mention,
    ordinal: int,
    config: TextualConfig,
) -> TextualOccurrence:
    part = segment.part_at(mention.start)
    block = part.block
    trigger = _trigger_before(segment.text, mention.start, config)
    return TextualOccurrence(
        ordinal=ordinal,
        raw_text=mention.raw[:200],
        evidence_excerpt=segment.excerpt(mention.start, mention.end),
        matched_by=mention.kind,
        confidence=_confidence(mention.kind, trigger is not None),
        page_number=block.page,
        page_estimated=block.page_estimated,
        paragraph_index=block.paragraph_index,
        table_index=block.table_index,
        row_index=block.row_index,
        cell_index=block.cell_index,
        trigger=trigger,
        section_heading=part.heading,
        target_section=_target_section(segment.text, mention.start, mention.end),
    )


def _confidence(kind: MatchKind, triggered: bool) -> Confidence:
    if kind in (MatchKind.CODE, MatchKind.CODE_AND_NAME):
        return Confidence.HIGH
    if kind is MatchKind.FUZZY_NAME:
        return Confidence.MEDIUM if triggered else Confidence.LOW
    return Confidence.HIGH if triggered else Confidence.MEDIUM


def _trigger_before(text: str, start: int, config: TextualConfig) -> str | None:
    """Frase disparadora en las ``trigger_window`` palabras anteriores, en la misma oración."""
    before = text[:start]
    sentence_end = None
    for match in _SENTENCE_END.finditer(before):
        sentence_end = match.end()
    if sentence_end is not None:
        before = before[sentence_end:]
    words = before.split()[-config.trigger_window :]
    window = " " + fold_phrase(" ".join(words)) + " "
    for phrase in sorted(config.trigger_phrases, key=len, reverse=True):
        if f" {phrase} " in window:
            return phrase
    return None


def _target_section(text: str, start: int, end: int) -> str | None:
    """«punto 5.2 del PR-SGG-000» o «PR-SGG-000, sección 5.2» -> ``"5.2"``."""
    before = _SECTION_BEFORE.search(text[max(0, start - _SECTION_LOOKAROUND) : start])
    if before:
        return before.group(1)
    after = _SECTION_AFTER.match(text[end : end + _SECTION_LOOKAROUND])
    return after.group(1) if after else None


# ----------------------------------------------------------------------------- normas externas


def _external_citations(segment: _Segment) -> list[ExternalCitation]:
    citations = []
    for match in _STANDARD.finditer(segment.text):
        prefix = re.sub(r"\s+", "", match.group(1)).upper()
        prefix = {"NCH": "NCh"}.get(prefix, prefix)
        standard = f"{prefix} {match.group(2)}" + (f"-{match.group(3)}" if match.group(3) else "")
        after = _CLAUSE_AFTER.match(segment.text[match.end() : match.end() + _SECTION_LOOKAROUND])
        before = _CLAUSE_BEFORE.search(
            segment.text[max(0, match.start() - _SECTION_LOOKAROUND) : match.start()]
        )
        clause = after.group(1) if after else (before.group(1) if before else None)
        part = segment.part_at(match.start())
        citations.append(
            ExternalCitation(
                standard=standard,
                year=match.group(4),
                clause=clause,
                ordinal=0,
                raw_text=match.group(0)[:200],
                evidence_excerpt=segment.excerpt(match.start(), match.end()),
                page_number=part.block.page,
                page_estimated=part.block.page_estimated,
                paragraph_index=part.block.paragraph_index,
                section_heading=part.heading,
            )
        )
    return citations


def _numbered(citation: ExternalCitation, ordinal: int) -> ExternalCitation:
    return replace(citation, ordinal=ordinal)


def _dedupe_externals(citations: list[ExternalCitation]) -> list[ExternalCitation]:
    seen: set[tuple[object, ...]] = set()
    unique = []
    for citation in citations:
        key = (
            citation.standard,
            citation.year,
            citation.clause,
            citation.page_number,
            citation.paragraph_index,
        )
        if key not in seen:
            seen.add(key)
            unique.append(citation)
    return unique


def standard_matches_norma(standard: str, norma: str) -> bool:
    """``"ISO 9001"`` corresponde a la norma ``"ISO 9001"`` o ``"SGC ISO 9001"``."""
    key = fold_phrase(standard)
    return bool(key) and f" {key} " in f" {fold_phrase(norma)} "

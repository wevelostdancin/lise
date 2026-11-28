"""JATS XML to one canonical full text with a byte/character provenance map.

Only standard-library XML parsing is used, with parameter entities and all
entity declarations disabled: a byte map computed on a guessed encoding or a
partially resolved DTD would be a lie. Text is normalised once, deterministically,
and each emitted piece keeps the expat byte range it came from, so a quote can
later be tied to exact source bytes or honestly reported as rewritten.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from xml.parsers import expat

from lise.ingest.errors import SourceError
from lise.ingest.offsets import NORMALIZER, SCHEMA, Block, OffsetMap, Run

MAX_JATS_BYTES = 8 * 1024 * 1024

__all__ = ["MAX_JATS_BYTES", "FullText", "JatsMetadata", "parse_jats"]

_FORMULA_TOKEN = " [formula] "
_WHITESPACE = frozenset(" \t\n\r\u00a0\u2007\u2009\u202f")
_FORMULA_ELEMENTS = frozenset({"disp-formula", "inline-formula", "math"})
_EXCLUDED_ELEMENTS = frozenset(
    {
        "journal-meta",
        "permissions",
        "contrib-group",
        "kwd-group",
        "history",
        "ack",
        "ref-list",
        "supplementary-material",
        "graphic",
        "media",
        "alternatives",
        "related-object",
        "article-categories",
        "back",
    }
)
#: Back matter a publisher may encode as a body section instead of `<ack>` or
#: `<kwd-group>`. Excluding it by element alone would make the canonical text
#: depend on which route fetched the same article.
_EXCLUDED_SEC_TYPES = frozenset(
    {"ack", "acknowledgements", "kwd-group", "keywords", "contrib-info"}
)
_ENCODING_RE = re.compile(r"encoding\s*=\s*(['\"])([^'\"]+)\1", re.IGNORECASE)
_SLUG_RE = re.compile(r"[^a-z0-9-]+")


@dataclass(frozen=True)
class JatsMetadata:
    """The bibliographic facts carried by the article header."""

    title: str
    authors: tuple[str, ...]
    abstract: str
    journal: str
    doi: str | None
    pmid: str | None
    pmcid: str | None
    published_at: str
    license: str


@dataclass(frozen=True)
class FullText:
    """Canonical text together with its metadata and byte-level provenance."""

    text: str
    metadata: JatsMetadata
    offset_map: OffsetMap


@dataclass
class _Piece:
    text: str
    raw_start: int
    raw_end: int


@dataclass
class _Frame:
    name: str
    attrs: dict[str, str]
    sec_path: tuple[str, ...]
    counters: dict[str, int] = field(default_factory=dict)
    contrib_index: int | None = None
    pubdate: dict[str, str] | None = None
    pubdate_rank: int = 1
    ident: str = ""
    row: int = 0
    excluded_section: bool = False

    def next(self, key: str) -> int:
        value = self.counters.get(key, 0) + 1
        self.counters[key] = value
        return value


@dataclass
class _BlockState:
    locator: str
    kind: str
    element: str
    separator: str = "\n\n"
    in_abstract: bool = False
    is_title: bool = False
    counter: tuple[_Frame, str, int] | None = None
    pieces: list[_Piece] = field(default_factory=list)
    text: str = ""
    runs: tuple[Run, ...] = ()


@dataclass
class _Capture:
    element: str
    key: str
    parts: list[str] = field(default_factory=list)


def _local(name: str) -> str:
    return name.rsplit(":", 1)[-1]


def _slug(value: str) -> str:
    lowered = value.lower().replace("|", "-")
    return _SLUG_RE.sub("-", lowered).strip("-")


def _nfc_with_origins(text: str, origins: list[int]) -> tuple[list[str], list[int]]:
    """Compose Unicode while keeping a piece index for every output char."""
    chars: list[str] = []
    mapped: list[int] = []
    index = 0
    while index < len(text):
        end = index + 1
        while end < len(text) and unicodedata.combining(text[end]) != 0:
            end += 1
        normalized = unicodedata.normalize("NFC", text[index:end])
        chars.extend(normalized)
        mapped.extend([origins[index]] * len(normalized))
        index = end
    return chars, mapped


_WHITESPACE_RUN = re.compile(r"[ \t\n\r\u00a0\u2007\u2009\u202f]+")


def _collapse_single(text: str) -> str:
    """NFC plus whitespace collapse for a block with no inline boundaries."""
    if not text.isascii():
        text = unicodedata.normalize("NFC", text)
    return _WHITESPACE_RUN.sub(" ", text).strip(" ")


def _normalize_pieces(pieces: list[_Piece], raw: bytes, base: int) -> tuple[str, tuple[Run, ...]]:
    """Collapse whitespace, strip edges, and keep exact raw runs for what remains.

    Most paragraphs are one text node: that case needs no per-character origin
    map, and it is the hot path of every ingest. Blocks split by inline markup
    use a per-piece NFC pass, and only a block whose pieces compose across an
    inline boundary falls back to the per-character algorithm.
    """
    if len(pieces) == 1:
        piece = pieces[0]
        text = _collapse_single(piece.text)
        if not text:
            return "", ()
        try:
            raw_text = raw[piece.raw_start : piece.raw_end].decode("utf-8", "strict")
        except UnicodeDecodeError:
            exact = False
        else:
            exact = raw_text == text
        return text, (Run(piece.raw_start, piece.raw_end, base, base + len(text), exact),)
    combined = "".join(piece.text for piece in pieces)
    flat_origins = [index for index, piece in enumerate(pieces) for _ in piece.text]
    if combined.isascii():
        chars = list(combined)
        origins = flat_origins
    else:
        per_piece = [unicodedata.normalize("NFC", piece.text) for piece in pieces]
        joined = "".join(per_piece)
        if joined == unicodedata.normalize("NFC", combined):
            chars = list(joined)
            origins = [index for index, piece in enumerate(per_piece) for _ in piece]
        else:
            chars, origins = _nfc_with_origins(combined, flat_origins)

    collapsed: list[str] = []
    collapsed_origins: list[int] = []
    for char, origin in zip(chars, origins, strict=True):
        if char in _WHITESPACE:
            if collapsed and collapsed[-1] == " ":
                continue
            collapsed.append(" ")
        else:
            collapsed.append(char)
        collapsed_origins.append(origin)
    while collapsed and collapsed[0] == " ":
        collapsed.pop(0)
        collapsed_origins.pop(0)
    while collapsed and collapsed[-1] == " ":
        collapsed.pop()
        collapsed_origins.pop()

    first_position: dict[int, int] = {}
    previous_origin = -1
    for position, origin in enumerate(collapsed_origins):
        if origin != previous_origin:
            first_position[origin] = position
            previous_origin = origin
    ordered = sorted(first_position)

    runs: list[Run] = []
    for order_index, index in enumerate(ordered):
        start_position = first_position[index]
        end_position = (
            first_position[ordered[order_index + 1]]
            if order_index + 1 < len(ordered)
            else len(collapsed)
        )
        piece_chars = collapsed[start_position:end_position]
        piece = pieces[index]
        try:
            raw_text = raw[piece.raw_start : piece.raw_end].decode("utf-8", "strict")
        except UnicodeDecodeError:
            exact = False
        else:
            # Compare against what was emitted, not against the source text:
            # NFC composition or whitespace collapse rewrites the span, and a
            # run that claims exactness for a rewritten span would let a quote
            # pretend to be verbatim.
            exact = raw_text == "".join(piece_chars)
        start = base + start_position
        run = Run(piece.raw_start, piece.raw_end, start, start + len(piece_chars), exact)
        if runs:
            previous = runs[-1]
            if (
                previous.exact
                and exact
                and previous.end == run.start
                and previous.raw_end == run.raw_start
            ):
                runs[-1] = Run(previous.raw_start, run.raw_end, previous.start, run.end, True)
                continue
        runs.append(run)
    return "".join(collapsed), tuple(runs)


def _collapse_text(text: str) -> str:
    return _collapse_single(text)


def _doi(value: str) -> str | None:
    text = value.strip().lower()
    for prefix in (
        "https://doi.org/",
        "http://doi.org/",
        "https://dx.doi.org/",
        "http://dx.doi.org/",
        "doi.org/",
        "doi:",
    ):
        if text.startswith(prefix):
            text = text[len(prefix) :]
            break
    return text.strip() or None


def _pmid(value: str) -> str | None:
    text = value.strip()
    if text.lower().startswith("pmid:"):
        text = text[5:]
    return text.strip() or None


def _pmcid(value: str) -> str | None:
    text = value.strip().upper()
    if text.startswith("PMC"):
        text = text[3:]
    text = text.strip()
    return f"PMC{text}" if text else None


def _author_name(parts: dict[str, str]) -> str:
    surname = parts.get("surname", "").strip()
    given = parts.get("given", "").strip()
    if not surname:
        return given
    initials = " ".join(token[0].upper() for token in given.split() if token)
    return f"{surname} {initials}".strip()


class _Parser:
    """One expat pass that builds blocks, metadata, runs, and the raw map."""

    def __init__(self, raw: bytes) -> None:
        self.raw = raw
        self.parser = expat.ParserCreate()
        self.parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
        self.parser.StartElementHandler = self._start
        self.parser.EndElementHandler = self._end
        self.parser.CharacterDataHandler = self._characters
        self.parser.EntityDeclHandler = self._forbidden_entity
        self.parser.UnparsedEntityDeclHandler = self._forbidden_entity
        self.parser.ExternalEntityRefHandler = self._forbidden_external
        self.parser.StartDoctypeDeclHandler = self._doctype

        self.frames: list[_Frame] = []
        self.blocks: list[_BlockState] = []
        self.open_blocks: list[tuple[str, _BlockState]] = []
        self.captures: list[_Capture] = []
        self.excluded = 0
        self.formula_depth = 0
        self.formula_implicit = False
        self.authors: dict[int, dict[str, str]] = {}
        self.ids: dict[str, str] = {}
        self.pubdates: list[tuple[int, str]] = []
        self.journal = ""
        self.license_ref = ""
        self.license_p = ""
        self.abstract_texts: list[str] = []
        self.title = ""
        self.pending: _Piece | None = None

    def _doctype(self, name: str, sysid: str | None, pubid: str | None, internal: bool) -> None:
        if internal:
            raise SourceError("jats", "DOCTYPE with an internal subset is not allowed")

    def _forbidden_entity(self, *args: object) -> None:
        raise SourceError("jats", "entity declarations are not allowed")

    def _forbidden_external(self, *args: object) -> int:
        raise SourceError("jats", "external entity references are not allowed")

    def _flush(self, raw_end: int) -> None:
        pending = self.pending
        if pending is None:
            return
        self.pending = None
        if self.open_blocks:
            self.open_blocks[-1][1].pieces.append(_Piece(pending.text, pending.raw_start, raw_end))

    def _start_tag_end(self, index: int) -> int:
        end = self.raw.find(b">", index)
        return end + 1 if end >= 0 else min(index + 1, len(self.raw))

    def _open(
        self,
        locator: str,
        kind: str,
        element: str,
        *,
        separator: str = "\n\n",
        in_abstract: bool = False,
        is_title: bool = False,
        counter: tuple[_Frame, str, int] | None = None,
    ) -> None:
        state = _BlockState(
            locator=locator,
            kind=kind,
            element=element,
            separator=separator,
            in_abstract=in_abstract,
            is_title=is_title,
            counter=counter,
        )
        self.blocks.append(state)
        self.open_blocks.append((element, state))

    def _close_block(self, element: str) -> None:
        if not self.open_blocks or self.open_blocks[-1][0] != element:
            return
        _, state = self.open_blocks.pop()
        text, runs = _normalize_pieces(state.pieces, self.raw, 0)
        if not text:
            self.blocks = [kept for kept in self.blocks if kept is not state]
            if state.counter is not None:
                frame, key, value = state.counter
                if frame.counters.get(key) == value:
                    frame.counters[key] -= 1
            return
        state.text = text
        state.runs = runs
        if state.in_abstract:
            self.abstract_texts.append(text)
        if state.is_title:
            self.title = text

    def _store_capture(self, capture: _Capture, closing: _Frame) -> None:
        text = _collapse_text("".join(capture.parts))
        key = capture.key
        if key == "journal":
            self.journal = text
        elif key.startswith("id:"):
            self.ids[key[3:]] = text
        elif key.startswith("author:"):
            _, index, field_name = key.split(":")
            self.authors.setdefault(int(index), {})[field_name] = text
        elif key.startswith("pubdate:"):
            field_name = key[len("pubdate:") :]
            for frame in (closing, *reversed(self.frames)):
                if frame.pubdate is not None:
                    frame.pubdate[field_name] = text
                    break
        elif key in ("license_ref", "license_p"):
            if key == "license_ref":
                self.license_ref = text
            else:
                self.license_p = text

    def _characters(self, data: str) -> None:
        for capture in self.captures:
            capture.parts.append(data)
        if self.excluded or self.formula_depth:
            return
        index = self.parser.CurrentByteIndex
        if self.pending is not None:
            self._flush(index)
        self.pending = _Piece(data, index, index)

    def _emit_formula(self, local: str, index: int, parent: _Frame, in_abstract: bool) -> None:
        raw_end = self._start_tag_end(index)
        token = _Piece(_FORMULA_TOKEN, index, raw_end)
        if self.open_blocks:
            self.open_blocks[-1][1].pieces.append(token)
            return
        base = "/".join(parent.sec_path)
        number = parent.next("formula")
        locator = f"{base}/formula:{number}" if base else f"formula:{number}"
        self._open(locator, "p", local, in_abstract=in_abstract)
        self.formula_implicit = True
        self.open_blocks[-1][1].pieces.append(token)

    def _start(self, name: str, attrs: dict[str, str]) -> None:
        index = self.parser.CurrentByteIndex
        self._flush(index)
        local = _local(name)
        parent = self.frames[-1] if self.frames else _Frame("", {}, ())
        names = tuple(frame.name for frame in self.frames)
        in_article_meta = "article-meta" in names
        in_abstract = "abstract" in names
        in_body = "body" in names

        excluded_section = (
            local == "sec" and attrs.get("sec-type", "").strip().lower() in _EXCLUDED_SEC_TYPES
        )
        if local in _EXCLUDED_ELEMENTS or excluded_section:
            self.excluded += 1

        if local == "journal-title" and "journal-meta" in names:
            self.captures.append(_Capture(local, "journal"))
        elif local == "article-id" and in_article_meta:
            self.captures.append(_Capture(local, f"id:{attrs.get('pub-id-type', '')}"))
        elif (
            local in ("surname", "given-names")
            and "name" in names
            and "contrib" in names
            and in_article_meta
        ):
            contrib = next(
                (frame for frame in reversed(self.frames) if frame.name == "contrib"), None
            )
            if contrib is not None and contrib.contrib_index is not None:
                field_name = "surname" if local == "surname" else "given"
                self.captures.append(
                    _Capture(local, f"author:{contrib.contrib_index}:{field_name}")
                )
        elif local in ("year", "month", "day") and any(
            frame.pubdate is not None for frame in self.frames
        ):
            self.captures.append(_Capture(local, f"pubdate:{local}"))
        elif (
            local in ("license_ref", "license_p") and "license" in names and "permissions" in names
        ):
            self.captures.append(_Capture(local, local))

        if local in _FORMULA_ELEMENTS and not self.excluded:
            if self.formula_depth == 0:
                self._emit_formula(local, index, parent, in_abstract)
            self.formula_depth += 1

        if local == "sec":
            base_slug = _slug(attrs.get("sec-type", ""))
            if base_slug:
                # Two sections may share a sec-type ("results", "results");
                # a locator that addresses both is not a locator.
                seen = parent.counters.get(f"sec-slug:{base_slug}", 0) + 1
                parent.counters[f"sec-slug:{base_slug}"] = seen
                slug = base_slug if seen == 1 else f"{base_slug}-{seen}"
            else:
                slug = str(parent.next("sec"))
            sec_path = (*parent.sec_path, f"sec:{slug}")
        elif local == "abstract":
            sec_path = ("abstract",)
        else:
            sec_path = parent.sec_path

        frame = _Frame(name=local, attrs=attrs, sec_path=sec_path)
        frame.excluded_section = excluded_section
        if local == "contrib" and in_article_meta:
            frame.contrib_index = parent.next("contrib")
        if local == "pub-date" and in_article_meta:
            frame.pubdate = {}
            frame.pubdate_rank = (
                0
                if attrs.get("date-type") == "pub"
                or attrs.get("pub-type") in ("epub", "collection")
                else 1
            )
        if local in ("fig", "table-wrap"):
            frame.ident = attrs.get("id", "")
            if local == "table-wrap" and not frame.ident:
                frame.ident = str(parent.next("table-wrap"))
        if local == "tr":
            ancestors = self.frames[:-1]
            table = next((item for item in reversed(ancestors) if item.name == "table"), parent)
            frame.row = table.next("row")
        self.frames.append(frame)

        if self.excluded or self.formula_depth > 1:
            return

        if local == "article-title" and in_article_meta:
            self._open("title", "title", local, is_title=True)
        elif (
            local == "title"
            and any(item.name == "sec" for item in self.frames)
            and not any(
                item.name in ("caption", "fig", "table-wrap", "list-item") for item in self.frames
            )
        ):
            self._open(
                "/".join((*frame.sec_path, "title")), "title", local, in_abstract=in_abstract
            )
        elif local in ("p", "preformat") and not (
            "caption" in names or "list-item" in names or "fig" in names or "table-wrap" in names
        ):
            if in_abstract or in_body:
                number = parent.next("p")
                base = "/".join(frame.sec_path)
                locator = f"{base}/p:{number}" if base else f"p:{number}"
                self._open(
                    locator,
                    "abstract" if in_abstract else "p",
                    local,
                    in_abstract=in_abstract,
                    counter=(parent, "p", number),
                )
        elif local == "fig" and (in_body or in_abstract):
            ident = frame.ident or str(parent.next("fig"))
            self._open(f"fig:{ident}/caption", "fig-caption", local)
        elif local == "table-wrap" and (in_body or in_abstract):
            self._open(f"table:{frame.ident}/caption", "table-caption", local)
        elif local in ("td", "th") and "table-wrap" in names:
            table_frame = next(
                (item for item in reversed(self.frames) if item.name == "table-wrap"), None
            )
            row_frame = next((item for item in reversed(self.frames) if item.name == "tr"), None)
            if table_frame is not None and row_frame is not None:
                column = row_frame.next("col")
                separator = ("\n\n" if row_frame.row == 1 else "\n") if column == 1 else "\t"
                self._open(
                    f"table:{table_frame.ident}/row:{row_frame.row}/col:{column}",
                    "table-row",
                    local,
                    separator=separator,
                )
        elif local == "list-item" and (in_body or in_abstract):
            number = parent.next("list-item")
            base = "/".join(frame.sec_path)
            locator = f"{base}/list-item:{number}" if base else f"list-item:{number}"
            self._open(
                locator,
                "list-item",
                local,
                in_abstract=in_abstract,
                counter=(parent, "list-item", number),
            )

    def _end(self, name: str) -> None:
        index = self.parser.CurrentByteIndex
        self._flush(index)
        local = _local(name)
        frame = self.frames.pop() if self.frames else _Frame("", {}, ())
        if self.captures and self.captures[-1].element == local:
            self._store_capture(self.captures.pop(), frame)
        if local == "pub-date" and frame.pubdate is not None:
            year = frame.pubdate.get("year", "")
            if year:
                date_parts = [year]
                for field_name in ("month", "day"):
                    value = frame.pubdate.get(field_name, "")
                    if value:
                        date_parts.append(value)
                self.pubdates.append((frame.pubdate_rank, "-".join(date_parts)))
        if local in _FORMULA_ELEMENTS and self.formula_depth > 0:
            self.formula_depth -= 1
            if self.formula_depth == 0 and self.formula_implicit:
                self.formula_implicit = False
                self._close_block(local)
        if (local in _EXCLUDED_ELEMENTS or frame.excluded_section) and self.excluded > 0:
            self.excluded -= 1
        if self.open_blocks and self.open_blocks[-1][0] == local:
            self._close_block(local)

    def parse(self) -> FullText:
        try:
            self.parser.Parse(self.raw, True)
        except expat.ExpatError as exc:
            raise SourceError(
                "jats", f"malformed XML at line {exc.lineno}, column {exc.offset}"
            ) from None
        self._flush(len(self.raw))

        text_parts: list[str] = []
        runs: list[Run] = []
        blocks: list[Block] = []
        cursor = 0
        for state in self.blocks:
            separator = state.separator if text_parts else ""
            offset = cursor + len(separator)
            shifted = tuple(
                Run(run.raw_start, run.raw_end, run.start + offset, run.end + offset, run.exact)
                for run in state.runs
            )
            text_parts.append(separator + state.text)
            runs.extend(shifted)
            blocks.append(
                Block(
                    state.locator,
                    state.kind,
                    offset,
                    offset + len(state.text),
                    min(run.raw_start for run in shifted),
                    max(run.raw_end for run in shifted),
                )
            )
            cursor = offset + len(state.text)
        text = "".join(text_parts)

        authors = tuple(
            _author_name(parts)
            for _, parts in sorted(self.authors.items(), key=lambda item: item[0])
        )
        published = min(self.pubdates, key=lambda item: item[0])[1] if self.pubdates else ""
        metadata = JatsMetadata(
            title=self.title,
            authors=authors,
            abstract="\n\n".join(self.abstract_texts),
            journal=self.journal,
            doi=_doi(self.ids.get("doi", "")),
            pmid=_pmid(self.ids.get("pmid", "")),
            pmcid=_pmcid(self.ids.get("pmcid", "")),
            published_at=published,
            license=(self.license_ref or self.license_p)[:300],
        )
        return FullText(
            text=text,
            metadata=metadata,
            offset_map=OffsetMap(
                schema=SCHEMA,
                normalizer=NORMALIZER,
                unicode_version=unicodedata.unidata_version,
                raw_sha256=hashlib.sha256(self.raw).hexdigest(),
                text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                chars=len(text),
                runs=tuple(runs),
                blocks=tuple(blocks),
            ),
        )


def parse_jats(raw: bytes) -> FullText:
    """Parse JATS bytes into canonical text, metadata, and its offset map."""
    if len(raw) > MAX_JATS_BYTES:
        raise SourceError("jats", f"input is larger than {MAX_JATS_BYTES} bytes")
    try:
        decoded = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise SourceError("jats", "input is not valid UTF-8") from None
    declaration = re.match(r"<\?xml[^>]*\?>", decoded)
    if declaration is not None:
        encoding = _ENCODING_RE.search(declaration.group(0))
        if encoding is not None and encoding.group(2).lower() != "utf-8":
            raise SourceError("jats", "declared encoding is not UTF-8")
    return _Parser(raw).parse()

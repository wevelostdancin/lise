"""BibTeX import from the researcher's own library, stdlib only.

Only @article and @inproceedings become papers: the fields are read as stated,
never invented. A PDF next to the .bib file is matched by citation key, DOI or
an explicit 'file' field and goes through the same PDF door (licence, parser,
artifact text). A missing PDF is reported, not treated as an import failure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lise.artifacts import ArtifactStore
from lise.ingest.license import LicensePolicy
from lise.ingest.pdf import FullTextParser, import_pdf
from lise.kernel import LiseStore
from lise.models import Lineage, Paper, ValidationError
from lise.service import attach_paper

__all__ = ["BibEntry", "BibImportItem", "import_bibtex", "parse_bibtex"]

_ENTRY = re.compile(r"@(article|inproceedings)\s*\{", re.IGNORECASE)
_CLEAN = re.compile(r"\\[a-zA-Z]+\s*")
_STEM = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class BibEntry:
    key: str
    kind: str
    title: str
    authors: tuple[str, ...]
    year: int | None
    doi: str | None
    journal: str | None
    file: str | None = None


@dataclass(frozen=True)
class BibImportItem:
    """One BibTeX entry's report; 'problem' carries an honest missing-PDF note."""

    ok: bool
    key: str
    paper_id: str | None = None
    full_text: bool = False
    pdf: str | None = None
    problem: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "key": self.key,
            "paper_id": self.paper_id,
            "full_text": self.full_text,
            "pdf": self.pdf,
            "problem": self.problem,
        }


def _matching_brace(text: str, start: int) -> int:
    depth = 0
    quoted = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if escaped:
            escaped = False
        elif char == "\\" and quoted:
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted and char == "{":
            depth += 1
        elif not quoted and char == "}":
            depth -= 1
            if depth == 0:
                return index
    raise ValueError("unclosed BibTeX entry")


def _split_fields(body: str) -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    quoted = False
    escaped = False
    for index, char in enumerate(body):
        if escaped:
            escaped = False
        elif char == "\\" and quoted:
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted and char in "{}":
            depth += 1 if char == "{" else -1
        elif not quoted and char == "," and depth == 0:
            parts.append(body[start:index])
            start = index + 1
    parts.append(body[start:])
    return [part.strip() for part in parts if part.strip()]


def _value(raw: str) -> str:
    text = raw.strip()
    if text.startswith("{"):
        end = _matching_brace(text, 0)
        text = text[1:end]
    elif text.startswith('"') and text.endswith('"'):
        text = text[1:-1]
    text = text.replace("\\&", "&").replace("\\%", "%").replace("\\_", "_")
    text = re.sub(r"\\[{}]", lambda match: match.group(0)[1], text)
    text = _CLEAN.sub("", text)
    return " ".join(text.split())


def _authors(raw: str) -> tuple[str, ...]:
    names: list[str] = []
    for person in re.split(r"\s+and\s+", raw, flags=re.IGNORECASE):
        person = person.strip()
        if not person:
            continue
        if "," in person:
            last, first = person.split(",", 1)
            names.append(" ".join((first.strip() + " " + last.strip()).split()))
        else:
            names.append(" ".join(person.split()))
    return tuple(names)


def parse_bibtex(text: str) -> tuple[BibEntry, ...]:
    """Read @article/@inproceedings entries, ignoring other BibTeX kinds."""
    entries: list[BibEntry] = []
    for match in _ENTRY.finditer(text):
        start = match.end() - 1
        try:
            end = _matching_brace(text, start)
        except ValueError:
            continue
        parts = _split_fields(text[start + 1 : end])
        if not parts:
            continue
        fields: dict[str, str] = {}
        for part in parts[1:]:
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
            fields[name.strip().lower()] = _value(value)
        year_text = fields.get("year", "")
        year_match = re.search(r"\b(1[5-9]\d{2}|20\d{2}|2100)\b", year_text)
        doi = fields.get("doi", "").strip()
        doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi, flags=re.IGNORECASE)
        entries.append(
            BibEntry(
                key=parts[0].strip(),
                kind=match.group(1).lower(),
                title=fields.get("title", ""),
                authors=_authors(fields.get("author", "")),
                year=int(year_match.group(1)) if year_match else None,
                doi=doi or None,
                journal=fields.get("journal") or fields.get("booktitle") or None,
                file=fields.get("file") or None,
            )
        )
    return tuple(entries)


def _stem(text: str) -> str:
    return _STEM.sub("_", text.lower()).strip("_")


def _doi_keys(doi: str | None) -> set[str]:
    if not doi:
        return set()
    clean = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi.strip(), flags=re.IGNORECASE)
    return {
        _stem(clean),
        _stem(clean.replace("/", "_")),
        _stem(clean.rsplit("/", 1)[-1]),
    }


def _find_pdf(entry: BibEntry, directory: Path | None) -> Path | None:
    if directory is None or not directory.is_dir():
        return None
    keys = {_stem(entry.key), *_doi_keys(entry.doi)}
    if entry.file:
        keys.add(_stem(Path(entry.file).name))
    keys.discard("")
    for candidate in sorted(directory.iterdir()):
        if candidate.is_file() and candidate.suffix.lower() == ".pdf":
            stem = _stem(candidate.stem)
            if stem in keys or any(key in stem for key in _doi_keys(entry.doi)):
                return candidate
    return None


def _local_id(entry: BibEntry) -> str:
    slug = _stem(entry.key)[:60].strip("_")
    return "bib-" + (slug or "entry")


def _attach_metadata(
    store: LiseStore,
    entry: BibEntry,
    *,
    session_id: str,
    topic_id: str | None,
    run_id: str | None,
    moment: datetime,
    doi: str | None,
    license: str,
    allowed_use: str,
) -> str:
    paper = Paper(
        title=entry.title,
        authors=entry.authors,
        year=entry.year or moment.year,
        doi=doi,
        source="local_file",
        retrieved_at=moment.isoformat(),
        license=license,
        allowed_use=allowed_use,
    )
    return attach_paper(
        store,
        paper,
        session_id=session_id,
        topic_id=topic_id,
        audit=f"imported BibTeX entry {entry.key}",
        lineage=Lineage(
            agent="researcher", tool="lise.ingest.bibtex", query=entry.key, run_id=run_id or ""
        ),
        run_id=run_id,
    )


def import_bibtex(
    store: LiseStore,
    artifacts: ArtifactStore,
    *,
    text: str | bytes,
    session_id: str,
    pdf_dir: Path | None = None,
    license: str = "",
    parser: str = "grobid",
    endpoint: str = "",
    parser_fn: FullTextParser | None = None,
    transport: Any = None,
    topic_id: str | None = None,
    run_id: str | None = None,
    now: datetime | None = None,
) -> tuple[BibImportItem, ...]:
    """Create one paper per entry, attaching a matching PDF through the PDF door."""
    source = text.decode("utf-8-sig", errors="replace") if isinstance(text, bytes) else text
    moment = now or datetime.now(UTC)
    results: list[BibImportItem] = []
    for entry in parse_bibtex(source):
        pdf = _find_pdf(entry, pdf_dir)
        doi = entry.doi or None
        if entry.year is None:
            results.append(
                BibImportItem(ok=False, key=entry.key, problem="BibTeX entry has no year")
            )
            continue
        if pdf is None and doi is None:
            results.append(
                BibImportItem(
                    ok=False,
                    key=entry.key,
                    problem="BibTeX entry has no DOI and no nearby PDF: refusing to invent an identifier",
                )
            )
            continue
        if pdf is None:
            # A metadata-only paper enters the corpus without the PDF door, so
            # it must pass the same licence gate before attach_paper is called.
            allowed_use, rejection = LicensePolicy().decide(license)
            if rejection is not None:
                results.append(BibImportItem(ok=False, key=entry.key, problem=rejection))
                continue
            try:
                paper_id = _attach_metadata(
                    store,
                    entry,
                    session_id=session_id,
                    topic_id=topic_id,
                    run_id=run_id,
                    moment=moment,
                    doi=doi,
                    license=license,
                    allowed_use=allowed_use,
                )
            except (ValidationError, ValueError, OSError) as exc:
                results.append(
                    BibImportItem(ok=False, key=entry.key, problem=f"attach refused: {exc}")
                )
                continue
            results.append(
                BibImportItem(
                    ok=True,
                    key=entry.key,
                    paper_id=paper_id,
                    problem="no PDF found nearby; metadata-only paper",
                )
            )
            continue
        item = import_pdf(
            store,
            artifacts,
            pdf=pdf.read_bytes(),
            filename=pdf.name,
            session_id=session_id,
            license=license,
            parser=parser,
            endpoint=endpoint,
            parser_fn=parser_fn,
            transport=transport,
            title=entry.title,
            authors=entry.authors,
            year=entry.year,
            topic_id=topic_id,
            run_id=run_id,
            doi=doi,
            local_id=None if doi else _local_id(entry),
            now=moment,
        )
        results.append(
            BibImportItem(
                ok=item.ok,
                key=entry.key,
                paper_id=item.paper_id,
                full_text=item.full_text,
                pdf=pdf.name if item.ok else None,
                problem=item.problem,
            )
        )
    return tuple(results)

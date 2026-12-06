"""The bridge from the lake to the corpus: candidates become citable papers.

In a live run the working corpus starts empty while the lake holds millions of
records. Without this bridge every candidate would be dropped as "unknown to the
corpus" and Wave 1 would read nothing. The materializer attaches a paper from
what the lake actually has: its identifiers, title, license and abstract, and --
when the body is open and present locally -- the parsed full text with its
offset map, so quotes from it stay verifiable.
"""

from __future__ import annotations

import gzip
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from lise.artifacts import ArtifactStore
from lise.ingest.license import LicensePolicy
from lise.ingest.pipeline import parse_jats_full_text
from lise.kernel import LiseStore
from lise.models import MAX_ABSTRACT_CHARS, Paper
from lise.service import attach_paper
from lise_lake.parsers.latex import ArxivLatexParser
from lise_lake.retriever import CandidateWork

__all__ = ["LakeMaterializer", "MaterializeReport", "MaterializeSkipped"]

#: What a record whose authors are not in the lake gets: the paper is real, the
#: byline is simply not part of a work record, and an empty tuple is refused.
UNKNOWN_AUTHORS: tuple[str, ...] = ("Unknown",)

_JATS_SUFFIXES = (".xml", ".xml.gz")
_LATEX_SUFFIXES = (".tar.gz", ".tgz")


@dataclass(frozen=True)
class MaterializeSkipped:
    """One candidate that could not become a paper, with the reason."""

    work_id: str
    reason: str


@dataclass(frozen=True)
class MaterializeReport:
    """What one materialization pass did; every skip is named, none is silent."""

    papers: Mapping[str, str] = field(default_factory=dict)
    created: int = 0
    enriched: int = 0
    abstracts: int = 0
    fulltexts: int = 0
    retracted: tuple[str, ...] = ()
    skipped: tuple[MaterializeSkipped, ...] = ()

    def paper_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.papers.values()))

    def merged(self, other: MaterializeReport) -> MaterializeReport:
        return MaterializeReport(
            papers={**dict(self.papers), **dict(other.papers)},
            created=self.created + other.created,
            enriched=self.enriched + other.enriched,
            abstracts=self.abstracts + other.abstracts,
            fulltexts=self.fulltexts + other.fulltexts,
            retracted=self.retracted + other.retracted,
            skipped=self.skipped + other.skipped,
        )


class LakeMaterializer:
    """Attach lake candidates to the corpus without inventing a single field."""

    def __init__(
        self,
        store: LiseStore,
        artifacts: ArtifactStore,
        *,
        fulltext_root: Path | None = None,
        policy: LicensePolicy | None = None,
        session_id: str = "materializer",
        run_id: str | None = None,
    ) -> None:
        self._store = store
        self._artifacts = artifacts
        self._fulltext_root = Path(fulltext_root) if fulltext_root is not None else None
        self._policy = policy if policy is not None else LicensePolicy()
        self._session_id = session_id
        self._run_id = run_id
        self._latex = ArxivLatexParser()

    # -- public ------------------------------------------------------------

    def materialize_candidates(
        self,
        candidates: Sequence[CandidateWork],
        *,
        fulltext_limit: int = 40,
    ) -> MaterializeReport:
        """Create or enrich a paper per candidate; retracted ones are reported.

        Order is the caller's order, so the same lake gives the same papers. A
        candidate that already has a paper is resolved by identifier before any
        write, which is what makes a second run a no-op.
        """
        papers: dict[str, str] = {}
        created = enriched = abstracts = fulltexts = 0
        retracted: list[str] = []
        skipped: list[MaterializeSkipped] = []
        budget = max(0, int(fulltext_limit))
        for candidate in candidates:
            if candidate.is_retracted:
                retracted.append(candidate.work_id)
                continue
            identifiers = self._identifiers(candidate)
            if not identifiers:
                skipped.append(MaterializeSkipped(candidate.work_id, "no identifier"))
                continue
            # The licence and the year are decided before the existing-paper
            # branch: enrichment writes text too, and a closed record must not
            # become citable just because its DOI is already in the corpus.
            year = self._year(candidate)
            if year is None:
                skipped.append(MaterializeSkipped(candidate.work_id, "no publication year"))
                continue
            allowed_use, refusal = self._policy.decide(candidate.license)
            if refusal is not None:
                skipped.append(MaterializeSkipped(candidate.work_id, refusal))
                continue
            existing = self._store.corpus().resolve_paper(identifiers)
            if existing is not None:
                papers[candidate.work_id] = existing
                attached = self._enrich(
                    existing, candidate, year, allowed_use, fulltext_allowed=budget > 0
                )
                if attached is not None:
                    enriched += 1
                    if attached == "fulltext":
                        fulltexts += 1
                        budget -= 1
                    else:
                        abstracts += 1
                continue
            body = self._fulltext(candidate) if budget > 0 else None
            abstract = candidate.abstract.strip()
            if body is not None:
                text, offset_map = body
                paper_id = self._attach(
                    candidate,
                    identifiers,
                    year,
                    allowed_use,
                    artifact_text=text,
                    artifact_map=offset_map,
                )
                fulltexts += 1
                budget -= 1
            elif abstract:
                paper_id = self._attach(
                    candidate,
                    identifiers,
                    year,
                    allowed_use,
                    artifact_text=abstract,
                    artifact_map=None,
                )
                abstracts += 1
            else:
                # No text at all: the paper still exists for retrieval and PRISMA,
                # and the harvester will exclude it as having no artifact.
                paper_id = self._attach(
                    candidate,
                    identifiers,
                    year,
                    allowed_use,
                    artifact_text=None,
                    artifact_map=None,
                )
            papers[candidate.work_id] = paper_id
            created += 1
        return MaterializeReport(
            papers=papers,
            created=created,
            enriched=enriched,
            abstracts=abstracts,
            fulltexts=fulltexts,
            retracted=tuple(retracted),
            skipped=tuple(skipped),
        )

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _identifiers(candidate: CandidateWork) -> dict[str, str]:
        schemes = ("doi", "pmid", "pmcid", "arxiv")
        return {
            scheme: str(candidate.identifiers[scheme])
            for scheme in schemes
            if candidate.identifiers.get(scheme)
        }

    @staticmethod
    def _year(candidate: CandidateWork) -> int | None:
        if candidate.year is not None:
            return int(candidate.year)
        day = str(candidate.published_day or "")
        if len(day) >= 4 and day[:4].isdigit():
            return int(day[:4])
        return None

    def _enrich(
        self,
        paper_id: str,
        candidate: CandidateWork,
        year: int,
        allowed_use: str,
        *,
        fulltext_allowed: bool,
    ) -> str | None:
        """Attach text to a paper that has none; never replace what it has.

        `year` is the candidate's own, validated field: a missing year is a skip
        before this call, never a substituted constant. Returns what was attached
        ("fulltext", "abstract") so the report's counters match the writes.
        """
        entity = self._store.corpus().get(paper_id)
        if entity is None or entity.payload.get("artifact_sha256"):
            return None
        if fulltext_allowed:
            body = self._fulltext(candidate)
            if body is not None:
                text, offset_map = body
                self._attach(
                    candidate,
                    self._identifiers(candidate),
                    year,
                    allowed_use,
                    artifact_text=text,
                    artifact_map=offset_map,
                )
                return "fulltext"
        abstract = candidate.abstract.strip()
        if abstract:
            self._attach(
                candidate,
                self._identifiers(candidate),
                year,
                allowed_use,
                artifact_text=abstract,
                artifact_map=None,
            )
            return "abstract"
        return None

    def _attach(
        self,
        candidate: CandidateWork,
        identifiers: Mapping[str, str],
        year: int,
        allowed_use: str,
        *,
        artifact_text: str | None,
        artifact_map: Mapping[str, object] | None,
    ) -> str:
        paper = Paper(
            title=candidate.title.strip() or "Untitled work from the lake",
            authors=UNKNOWN_AUTHORS,
            year=year,
            abstract=candidate.abstract.strip()[:MAX_ABSTRACT_CHARS],
            pmid=identifiers.get("pmid"),
            pmcid=identifiers.get("pmcid"),
            doi=identifiers.get("doi"),
            arxiv_id=identifiers.get("arxiv"),
            source="openalex",
            published_at=str(candidate.published_day or ""),
            license=candidate.license,
            allowed_use=allowed_use,
            is_retracted=False,
        )
        return attach_paper(
            self._store,
            paper,
            session_id=self._session_id,
            artifact_store=self._artifacts,
            artifact_text=artifact_text,
            artifact_map=artifact_map,
            run_id=self._run_id,
        )

    def _local_body(self, uri: str) -> tuple[str, bytes] | None:
        """The committed body file for one `oa_body_uri`, if it is on disk."""
        if not uri:
            return None
        parts = urlsplit(uri)
        name = Path(parts.path).name if parts.scheme else Path(uri).name
        candidates: list[Path] = []
        if not parts.scheme and Path(uri).is_file():
            candidates.append(Path(uri))
        if self._fulltext_root is not None and name:
            candidates.append(self._fulltext_root / name)
        for path in candidates:
            if not path.is_file():
                continue
            raw = path.read_bytes()
            if path.name.lower().endswith(".gz") and not path.name.lower().endswith(".tar.gz"):
                raw = gzip.decompress(raw)
            return path.name, raw
        return None

    def _fulltext(self, candidate: CandidateWork) -> tuple[str, Mapping[str, object]] | None:
        """Parse an open body into canonical text and its offset map."""
        if not candidate.is_oa:
            return None
        local = self._local_body(candidate.oa_body_uri)
        if local is None:
            return None
        name, raw = local
        lowered = name.lower()
        try:
            if lowered.endswith(_JATS_SUFFIXES):
                parsed = parse_jats_full_text(raw)
            elif lowered.endswith(_LATEX_SUFFIXES):
                parsed = self._latex.parse_archive(raw)
            else:
                return None
        except Exception:
            # A body we cannot parse is not a full text: the abstract path stays
            # available, and the caller sees the paper as an abstract read.
            return None
        if not parsed.text.strip():
            return None
        return parsed.text, parsed.offset_map

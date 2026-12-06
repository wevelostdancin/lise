"""Wave 2b: Zoom-In, the narrow read that the canonical pass can miss.

A numeric fact that lives only in Table 3 is invisible to a 20-claim canonical
set. The block index finds it; this wave sends the model that block alone and
translates the answer's offsets back to the article through the prompt map.
"""

from __future__ import annotations

from lise.artifacts import ArtifactStore
from lise.extractor import (
    EXTRACTION_SYSTEM_PROMPT,
    RESPONSE_FORMAT,
    ExtractionPrompt,
    ExtractorClient,
)
from lise.kernel import LiseStore
from lise.lexicon import extract_local_abbreviations
from lise.models import ValidationError
from lise_swarm.committer import SingleWriterCommitter, SpendLedger
from lise_swarm.harvesting import (
    HarvestReport,
    claims_from_response,
    complete,
    normalized_facet_claims,
    record_coverage,
    record_extraction,
    schema_sha256,
    write_claims,
)

__all__ = ["ZOOM_MAX_CHARS", "ZOOM_PROMPT_VERSION", "Tier3ZoomInExtractor"]

#: One block, not a paper: a thousand and a half characters is the whole ask.
ZOOM_MAX_CHARS = 1_500
ZOOM_PROMPT_VERSION = "swarm.zoom/1"

_ZOOM_SYSTEM = (
    EXTRACTION_SYSTEM_PROMPT
    + " You see one excerpt from one paper, not the whole text; quote only from"
    " the excerpt, and use the block locator you are given."
)


class Tier3ZoomInExtractor:
    """Read one indexed block of an already-covered paper."""

    def __init__(
        self,
        store: LiseStore,
        artifacts: ArtifactStore,
        extractor: ExtractorClient,
        committer: SingleWriterCommitter,
        *,
        session_id: str,
        topic_id: str | None = None,
        run_id: str | None = None,
        domain: str = "biomed",
        budget: int | None = None,
    ) -> None:
        self._store = store
        self._artifacts = artifacts
        self._extractor = extractor
        self._config = getattr(extractor, "config", None)
        self._committer = committer
        self._session_id = session_id
        self._topic_id = topic_id
        self._run_id = run_id
        self._domain = domain
        self._budget = budget

    def _block(self, paper_id: str, locator: str) -> tuple[str, int, int, str]:
        with self._store.locked() as conn:
            row = conn.execute(
                "SELECT kind, start, end, body FROM paper_blocks"
                " WHERE paper_id = ? AND locator = ? ORDER BY kind, start LIMIT 1",
                (paper_id, locator),
            ).fetchone()
        if row is None:
            raise ValidationError(f"paper {paper_id} has no block {locator!r}")
        return str(row["kind"]), int(row["start"]), int(row["end"]), str(row["body"])

    async def extract(
        self, paper_id: str, locator: str, *, ledger: SpendLedger | None = None
    ) -> HarvestReport:
        if ledger is not None and self._budget is not None and ledger.spent_tokens >= self._budget:
            return HarvestReport()
        paper = self._store.corpus().get(paper_id)
        if paper is None or paper.kind != "paper":
            raise ValidationError(f"unknown paper {paper_id!r}")
        digest = paper.payload.get("artifact_sha256")
        if not isinstance(digest, str) or not digest:
            raise ValidationError(f"paper {paper_id} has no artifact to cite")
        kind, start, _end, body = self._block(paper_id, locator)
        excerpt = body[:ZOOM_MAX_CHARS]
        prompt = ExtractionPrompt(
            paper_id=paper_id,
            artifact_sha256=digest,
            prompt_version=ZOOM_PROMPT_VERSION,
            schema_sha256=schema_sha256(_ZOOM_SYSTEM),
            text=excerpt,
            messages=(
                {"role": "system", "content": _ZOOM_SYSTEM},
                {
                    "role": "user",
                    "content": f"Block {locator} ({kind}):\n{excerpt}",
                },
            ),
            response_format=RESPONSE_FORMAT,
            segments=((0, start, len(excerpt)),),
            abbreviations=tuple(
                sorted(
                    (item.short, item.long)
                    for item in extract_local_abbreviations(excerpt).values()
                )
            ),
        )
        raw = await complete(self._extractor, prompt)
        if ledger is not None:
            ledger.record_call(
                prompt_tokens=raw.prompt_tokens, completion_tokens=raw.completion_tokens
            )
        # Every block a JATS table produces is a table block: a parsed table
        # indexes its cells as "table-row", and calling that full text would
        # silently upgrade a cell into article prose.
        evidence_tier = "table" if kind.startswith("table") else "full_text"
        claims, rejected, dropped, reasons, normalized = claims_from_response(
            prompt,
            raw,
            evidence_tier=evidence_tier,
            session_id=self._session_id,
            topic_id=self._topic_id,
            run_id=self._run_id,
        )
        if ledger is not None:
            ledger.record_rejections(rejected)
        record_extraction(
            ledger,
            paper_id=paper_id,
            prompt=prompt,
            raw=raw,
            config=self._config,
            reasons=reasons,
            evidence_tier="table",
        )
        if dropped:
            await self._committer.submit(
                self._store.add_audit,
                "agent",
                "dropped_response_keys",
                self._session_id,
                "dropped extractor keys: " + ", ".join(dropped),
                self._run_id,
            )
        # The model names the block; the wave's locator is the addressable one.
        stamped = [
            {
                **payload,
                "locator": locator,
                "quote_offsets": payload["quote_offsets"],
            }
            for payload in claims
        ]
        ids = await self._committer.submit(
            write_claims,
            self._store,
            self._artifacts,
            stamped,
            session_id=self._session_id,
            topic_id=self._topic_id,
            run_id=self._run_id,
        )
        await self._committer.submit(
            record_coverage,
            self._store,
            paper_id=paper_id,
            artifact_sha256=digest,
            pass_kind="section_zoom",
            scope_key=locator,
            domain=self._domain,
            prompt=prompt,
            model=raw.model,
            claims_written=len(ids),
            run_id=self._run_id,
        )
        return HarvestReport(
            papers=1,
            paper_ids=(paper_id,),
            claims=len(ids),
            claims_rejected=rejected,
            normalized_facets=normalized,
            flat_shape_claims=normalized_facet_claims(raw),
            dropped_response_keys=dropped,
            calls=1,
            prompt_tokens=raw.prompt_tokens,
            completion_tokens=raw.completion_tokens,
        )

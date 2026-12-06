"""Executable tour of the public library API: an artifact-bound corpus.

This is the quickstart linked from the README. It walks one paper through the
whole provenance chain - artifact, claim with exact offsets, refusal of a
forged quote, hypothesis with evidence, citecheck - using only the standard
library and `lise` itself, and it runs inside the normal test suite:

    UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest tests/test_quickstart.py -q
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from lise.artifacts import FileArtifactStore, normalize_text
from lise.kernel import SqliteKernel
from lise.models import Claim, Lineage, Paper, ValidationError
from lise.service import (
    add_evidence,
    attach_claim,
    attach_paper,
    citecheck,
    create_hypothesis,
    update_hypothesis,
)

SESSION = "s1"
RUN_ID = "run-quickstart"
TEXT = "ROCK inhibition raised phagocytosis in RPE cells. The effect was dose dependent."


def test_quickstart_proves_every_quote(tmp_path: Path) -> None:
    """Build a tiny corpus and prove that a quote is checked against its text."""
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    with SqliteKernel(tmp_path / "research.db") as store:
        store.add_run(RUN_ID, model="quickstart", prompt_version="p1")
        lineage = Lineage(agent="quickstart", run_id=RUN_ID)

        # The artifact is content-addressed: the database keeps the digest, the
        # text itself lives in the artifact store.
        paper = Paper(
            title="ROCK inhibition in the retinal pigment epithelium",
            authors=("Doe J",),
            year=2026,
            doi="10.1000/rock",
            lineage=lineage,
        )
        paper_id = attach_paper(
            store,
            paper,
            session_id=SESSION,
            artifact_store=artifacts,
            artifact_text=TEXT,
            run_id=RUN_ID,
        )
        entity = store.corpus().get(paper_id)
        assert entity is not None
        assert (
            entity.payload["artifact_sha256"]
            == hashlib.sha256(normalize_text(TEXT).encode("utf-8")).hexdigest()
        )

        # The same DOI as a URL, in a different session: one paper, not two.
        repeated = attach_paper(
            store,
            Paper(paper.title, paper.authors, 2026, doi="https://doi.org/10.1000/ROCK"),
            session_id="s2",
        )
        assert repeated == paper_id

        # Offsets are character offsets in the normalised artifact text.
        normalized = normalize_text(TEXT)
        start = normalized.index("ROCK inhibition raised phagocytosis")
        quote = normalized[start : start + 35]

        def make_claim(text: str, claim_quote: str) -> Claim:
            return Claim(
                text=text,
                paper_id=paper_id,
                locator="p.3:fig2",
                quote=claim_quote,
                quote_offsets=(start, start + len(claim_quote)),
                lineage=lineage,
            )

        claim_id = attach_claim(
            store,
            make_claim("ROCK inhibition raises phagocytosis", quote),
            session_id=SESSION,
            artifact_store=artifacts,
            run_id=RUN_ID,
        )

        # Same length, different words: only the real text can reject this.
        forged = "ROCK inhibition RAISED phagocytosis"
        assert len(forged) == len(quote)
        with pytest.raises(ValidationError):
            attach_claim(
                store,
                make_claim("A hallucinated claim", forged),
                session_id=SESSION,
                artifact_store=artifacts,
            )

        hypothesis_id = create_hypothesis(
            store, "ROCK inhibition helps RPE", session_id=SESSION, run_id=RUN_ID
        )
        add_evidence(
            store,
            hypothesis_id,
            claim_id,
            relation="supports",
            justification="the dose-dependent phagocytosis increase supports the hypothesis",
            session_id=SESSION,
        )
        result = update_hypothesis(
            store, hypothesis_id, status="supported", session_id=SESSION, run_id=RUN_ID
        )
        assert result["status"] == "supported"
        assert result["version"] == 2

        report = citecheck(store, hypothesis_id, artifact_store=artifacts)
        assert report.ok
        assert report.as_dict()["hypothesis_id"] == hypothesis_id
        assert store.get_run(RUN_ID) is not None

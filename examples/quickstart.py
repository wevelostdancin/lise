"""Executable quickstart: an artifact-bound, provenance-checked corpus.

Run with:
    UV_CACHE_DIR="$PWD/.uv-cache" uv run python examples/quickstart.py

Only the Python standard library and lise itself are used.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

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


def main() -> None:
    """Build a tiny corpus and show that every quote is checked against its text."""
    with tempfile.TemporaryDirectory(prefix="lise-quickstart-") as tmp:
        artifacts = FileArtifactStore(Path(tmp) / "artifacts")
        with SqliteKernel(Path(tmp) / "research.db") as store:
            store.add_run(RUN_ID, model="quickstart", prompt_version="p1")
            lineage = Lineage(agent="quickstart", run_id=RUN_ID)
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
            print(f"paper_id: {paper_id}")
            print(f"artifact sha256: {entity.payload['artifact_sha256']}")
            print(f"artifact directory: {artifacts.root}")

            # The same DOI as a URL, in a different session: no second node.
            repeated = attach_paper(
                store,
                Paper(paper.title, paper.authors, 2026, doi="https://doi.org/10.1000/ROCK"),
                session_id="s2",
            )
            print(f"duplicate attach reused paper_id: {repeated == paper_id}")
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
            print(f"claim_id: {claim_id}")

            # Same length, different words: only the real text can reject this.
            forged = "ROCK inhibition RAISED phagocytosis"
            assert len(forged) == len(quote)
            try:
                attach_claim(
                    store,
                    make_claim("A hallucinated claim", forged),
                    session_id=SESSION,
                    artifact_store=artifacts,
                )
            except ValidationError as exc:
                print(f"forged quote rejected: {exc}")
            else:
                raise AssertionError("a hallucinated quote entered the corpus")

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
            print(f"hypothesis: {hypothesis_id} status={result['status']} v{result['version']}")

            report = citecheck(store, hypothesis_id, artifact_store=artifacts)
            print("citecheck:")
            print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
            assert report.ok
            assert store.get_run(RUN_ID) is not None


if __name__ == "__main__":
    main()

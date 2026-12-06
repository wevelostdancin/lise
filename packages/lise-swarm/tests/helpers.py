"""Deterministic test doubles and corpus helpers for the swarm tests."""

from __future__ import annotations

import json

from lise.artifacts import InMemoryArtifactStore
from lise.extractor import ExtractionPrompt, RawExtraction
from lise.kernel import SqliteKernel
from lise.models import Paper
from lise.service import attach_paper

TEXT = (
    "Methods: mice received a ketogenic diet.\n"
    "Results: ketogenic diet reduced tumour volume to 140 mm3.\n"
)

#: Every facet the extractor contract asks for; a missing one is a refusal.
FACETS = {
    "system": "mouse, C57BL/6",
    "intervention": "ketogenic diet",
    "outcome": "tumour volume",
    "outcome_class": "tumor_burden",
    "direction": "decrease",
    "study_type": "in_vivo",
    "sample_size": "16",
    "analysis_scope": "primary",
    "timepoint": "day 20",
}


class FakeExtractor:
    """Deterministic transport: quotes a line of the prompt, counts its calls."""

    def __init__(self, *, with_context: bool = False, bad_claims: int = 0) -> None:
        self.calls: list[ExtractionPrompt] = []
        self.with_context = with_context
        self.bad_claims = bad_claims

    def complete(self, prompt: ExtractionPrompt) -> RawExtraction:
        self.calls.append(prompt)
        lines = [line.strip() for line in prompt.text.splitlines() if line.strip()]
        quote = next((line for line in lines if "reduced" in line.lower()), "")
        if not quote:
            quote = lines[0] if lines else ""
        claims: list[dict[str, object]] = [
            {
                "text": f"Finding about {quote[:40]}",
                "quote": quote,
                "locator": "Results",
                "facets": dict(FACETS),
            }
        ]
        for index in range(self.bad_claims):
            claims.append(
                {
                    "text": f"Unquoted claim {index}",
                    "quote": "this sentence is not in the paper at all",
                    "locator": "Results",
                    "facets": dict(FACETS),
                }
            )
        payload: dict[str, object] = {"claims": claims}
        # The transport answers what the prompt asked for: only a prompt with the
        # arms array gets arms and a claim-side reference back. That is what makes
        # the abstract wave (no arms) and the full-text wave (arms) one harness.
        if prompt.include_contexts:
            context_line = next((line for line in lines if "mice received" in line.lower()), "")
            if context_line:
                claims[0]["context"] = "arm_kd"
                payload["contexts"] = [
                    {
                        "name": "arm_kd",
                        "system": "mouse",
                        "study_type": "in_vivo",
                        "intervention": "ketogenic diet",
                        "dosage_regime": "6:1 ketogenic diet",
                        "locator": "Methods",
                        "quote": context_line,
                    }
                ]
        return RawExtraction(
            raw_json=json.dumps(payload),
            model="fake",
            prompt_tokens=11,
            completion_tokens=5,
        )


def make_paper(
    kernel: SqliteKernel,
    artifacts: InMemoryArtifactStore,
    *,
    doi: str,
    text: str = TEXT,
    year: int = 2020,
    retracted: bool = False,
) -> str:
    """Attach one open-access paper with its artifact and return its id."""
    return attach_paper(
        kernel,
        Paper(
            title=f"Study {doi}",
            authors=("A",),
            year=year,
            doi=doi,
            published_at=f"{year}-01-01",
            allowed_use="open",
            license="cc-by",
            is_retracted=retracted,
            retraction_checked_at="2026-01-01" if retracted else None,
        ),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=text,
    )

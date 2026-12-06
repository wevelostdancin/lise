"""14.B — evidence roles that do not decide, and GRADE-lite certainty."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest

from lise.kernel import SCHEMA_VERSION, SqliteKernel
from lise.models import (
    CERTAINTY_LEVELS,
    CERTAINTY_REASONS,
    DIRECTIONAL_EVIDENCE_RELATIONS,
    EVIDENCE_RELATIONS,
    Claim,
    Paper,
    ValidationError,
)
from lise.report import investigate, render_markdown
from lise.resolve import contradiction_matrix
from lise.service import add_evidence, attach_claim, attach_paper, create_hypothesis

_FACETS = {
    "system": "rat",
    "intervention": "ROCK inhibition",
    "outcome": "phagocytosis",
    "outcome_class": "immune_response",
    "direction": "increase",
    "study_type": "in_vivo",
    "sample_size": "12",
    "analysis_scope": "primary",
    "timepoint": "day 20",
}
_QUOTE = "ROCK inhibition raised phagocytosis"


def _attach(
    kernel: SqliteKernel,
    hypothesis_id: str,
    *,
    name: str,
    direction: str = "increase",
    relation: str = "supports",
    **kwargs: Any,
) -> str:
    paper_id = attach_paper(
        kernel,
        Paper(title=name, authors=("Doe J",), year=2024, pmid=f"pmid-{name}"),
        session_id="s1",
    )
    claim_id = attach_claim(
        kernel,
        Claim(
            text=f"{name} raises phagocytosis",
            paper_id=paper_id,
            locator="p.3:fig2",
            quote=_QUOTE,
            quote_offsets=(0, len(_QUOTE)),
            facets={**_FACETS, "direction": direction},
        ),
        session_id="s1",
        require_artifact=False,
    )
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        relation=relation,
        justification="the claim bears on the question",
        session_id="s1",
        **kwargs,
    )
    return claim_id


def _one_claim(kernel: SqliteKernel) -> tuple[str, str]:
    hypothesis_id = create_hypothesis(kernel, "Does inhibition help?", session_id="s1")
    claim_id = _attach(kernel, hypothesis_id, name="Solo")
    return hypothesis_id, claim_id


def test_schema_v13_adds_a_checked_certainty_axis(kernel: SqliteKernel) -> None:
    assert SCHEMA_VERSION == 13
    with kernel.locked() as conn:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(corpus_links)")}
    assert {"certainty", "certainty_reasons"} <= columns

    hypothesis_id, claim_id = _one_claim(kernel)
    with pytest.raises(sqlite3.IntegrityError), kernel.write_transaction() as conn:
        conn.execute(
            "INSERT INTO corpus_links"
            " (src_id, dst_id, rel, version, confidence, reviewer_id, created_at,"
            "  justification, source, certainty)"
            " VALUES (?, ?, 'context', 1, 1.0, 'agent', '2026-01-01', 'why', 'p', 'bogus')",
            (hypothesis_id, claim_id),
        )


def test_non_directional_roles_do_not_change_matrix_verdicts(kernel: SqliteKernel) -> None:
    empty = create_hypothesis(kernel, "Only context?", session_id="s1")
    assert contradiction_matrix(kernel, empty)["claims"] == []
    _attach(kernel, empty, name="ContextOnly", relation="context")
    _attach(kernel, empty, name="RefinesOnly", relation="refines")
    assert contradiction_matrix(kernel, empty)["claims"] == []
    assert all(v == 0 for v in contradiction_matrix(kernel, empty)["summary"].values())

    hypothesis_id = create_hypothesis(kernel, "Opposite results?", session_id="s1")
    _attach(kernel, hypothesis_id, name="One", direction="increase", relation="supports")
    _attach(kernel, hypothesis_id, name="Two", direction="decrease", relation="refutes")
    baseline = contradiction_matrix(kernel, hypothesis_id)["summary"]
    assert baseline["contradiction"] == 1

    _attach(kernel, hypothesis_id, name="Three", direction="increase", relation="refines")
    _attach(kernel, hypothesis_id, name="Four", direction="decrease", relation="context")
    after = contradiction_matrix(kernel, hypothesis_id)
    assert after["summary"] == baseline
    assert len(after["claims"]) == 2


def test_unknown_relation_is_still_refused(kernel: SqliteKernel) -> None:
    hypothesis_id, claim_id = _one_claim(kernel)
    with pytest.raises(ValidationError, match="unknown evidence relation"):
        add_evidence(
            kernel,
            hypothesis_id,
            claim_id,
            relation="causes",
            justification="not a known role",
            session_id="s1",
        )


@pytest.mark.parametrize(
    ("certainty", "reasons"),
    [
        ("low", ()),
        ("moderate", ()),
        ("very_low", ()),
        ("high", ("risk_of_bias",)),
        ("low", ("publication_bias", "made_up")),
        ("bogus", ("risk_of_bias",)),
    ],
)
def test_certainty_rules_refuse_unexplained_or_unknown_values(
    kernel: SqliteKernel, certainty: str, reasons: tuple[str, ...]
) -> None:
    hypothesis_id, claim_id = _one_claim(kernel)
    with pytest.raises(ValidationError):
        add_evidence(
            kernel,
            hypothesis_id,
            claim_id,
            relation="refines",
            justification="a different edge",
            session_id="s1",
            certainty=certainty,
            certainty_reasons=reasons,
        )


def test_certainty_and_reasons_round_trip_through_the_link(kernel: SqliteKernel) -> None:
    hypothesis_id, claim_id = _one_claim(kernel)
    result = add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        relation="refines",
        justification="narrower than the claim",
        session_id="s1",
        certainty="low",
        certainty_reasons=("risk_of_bias", "imprecision"),
    )
    assert result["certainty"] == "low"
    assert result["certainty_reasons"] == ["imprecision", "risk_of_bias"]

    (link,) = [link for link in kernel.corpus().links_of(hypothesis_id) if link.rel == "refines"]
    assert link.certainty == "low"
    assert json.loads(link.certainty_reasons) == ["imprecision", "risk_of_bias"]
    assert kernel.corpus().link_versions(hypothesis_id, claim_id, "refines")[0].certainty == "low"


def test_report_and_matrix_display_certainty_without_changing_verdicts(
    kernel: SqliteKernel,
) -> None:
    hypothesis_id = create_hypothesis(kernel, "Does inhibition help?", session_id="s1")
    _attach(kernel, hypothesis_id, name="One", direction="increase", relation="supports")
    _attach(kernel, hypothesis_id, name="Two", direction="decrease", relation="refutes")
    high = contradiction_matrix(kernel, hypothesis_id)

    claim_id = attach_paper_and_claim(kernel)
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        relation="context",
        justification="background only",
        session_id="s1",
        certainty="moderate",
        certainty_reasons=("indirectness",),
    )
    report = investigate(kernel, hypothesis_id, require_artifact=False)
    matrix = contradiction_matrix(kernel, hypothesis_id)

    assert matrix["summary"] == high["summary"]
    assert {claim["claim_id"] for claim in matrix["claims"]} == {
        claim["claim_id"] for claim in high["claims"]
    }
    assert report["evidence_certainty"] == {
        "levels": {"high": 2},
        "reasons": [],
    }
    markdown = render_markdown(report)
    assert "certainty" in markdown
    assert "evidence" in markdown.lower()


def test_report_marks_a_downgraded_evidence_row(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Does inhibition help?", session_id="s1")
    _attach(kernel, hypothesis_id, name="One", direction="increase", relation="supports")
    _attach(
        kernel,
        hypothesis_id,
        name="Two",
        direction="decrease",
        relation="refutes",
        certainty="low",
        certainty_reasons=("risk_of_bias", "publication_bias"),
    )
    report = investigate(kernel, hypothesis_id, require_artifact=False)
    assert report["evidence_certainty"] == {
        "levels": {"high": 1, "low": 1},
        "reasons": ["publication_bias", "risk_of_bias"],
    }
    markdown = render_markdown(report)
    assert "low" in markdown
    assert "risk_of_bias" in markdown
    assert "publication_bias" in markdown
    assert report["matrix"]["contradiction"] == 1


def attach_paper_and_claim(kernel: SqliteKernel) -> str:
    """An extra claim used only for a non-directional context edge."""
    paper_id = attach_paper(
        kernel,
        Paper(title="Context", authors=("Doe J",), year=2024, pmid="pmid-context"),
        session_id="s1",
    )
    return attach_claim(
        kernel,
        Claim(
            text="Context raises phagocytosis",
            paper_id=paper_id,
            locator="p.1",
            quote=_QUOTE,
            quote_offsets=(0, len(_QUOTE)),
            facets=dict(_FACETS),
        ),
        session_id="s1",
        require_artifact=False,
    )


def test_role_and_certainty_vocabularies_are_closed() -> None:
    assert {"supports", "refutes", "neutral", "refines", "context"} == EVIDENCE_RELATIONS
    assert {"supports", "refutes", "neutral"} == DIRECTIONAL_EVIDENCE_RELATIONS
    assert CERTAINTY_LEVELS == ("high", "moderate", "low", "very_low")
    assert (
        frozenset(
            {"risk_of_bias", "inconsistency", "indirectness", "imprecision", "publication_bias"}
        )
        == CERTAINTY_REASONS
    )

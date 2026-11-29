"""Tests for the read-only hypothesis report."""

from __future__ import annotations

import json

import pytest

from lise.cli import main
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper, ValidationError
from lise.report import investigate, render_markdown
from lise.service import add_evidence, attach_claim, attach_paper, create_hypothesis

_HYP = "Does ROCK inhibition raise phagocytosis?"
_QUOTE = "ROCK inhibition raised phagocytosis in RPE cells"
_FACETS = {
    "system": "RPE cells",
    "intervention": "ROCK inhibition",
    "outcome": "phagocytosis",
    "direction": "increase",
    "study_type": "in_vitro",
}


def _paper(pmid: str = "pmid-1") -> Paper:
    return Paper(title="Paper", authors=("Doe J",), year=2026, pmid=pmid)


def _claim(paper_id: str, text: str = "ROCK inhibition raises phagocytosis") -> Claim:
    return Claim(
        text=text,
        paper_id=paper_id,
        locator="p.3:fig2",
        quote=_QUOTE,
        quote_offsets=(0, len(_QUOTE)),
        facets=dict(_FACETS),
    )


def _corpus(kernel: SqliteKernel) -> tuple[str, str, str]:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    supports = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    refutes = attach_claim(
        kernel,
        _claim(paper_id, text="ROCK inhibition does not raise phagocytosis"),
        session_id="s1",
        require_artifact=False,
    )
    hypothesis_id = create_hypothesis(kernel, _HYP, session_id="s1")
    add_evidence(
        kernel,
        hypothesis_id,
        supports,
        relation="supports",
        justification="the measured increase",
        session_id="s1",
    )
    add_evidence(
        kernel,
        hypothesis_id,
        refutes,
        relation="refutes",
        justification="the null result",
        session_id="s1",
    )
    return hypothesis_id, supports, refutes


def test_the_report_summarises_evidence_and_names_the_contradiction(kernel: SqliteKernel) -> None:
    hypothesis_id, supports, refutes = _corpus(kernel)

    report = investigate(kernel, hypothesis_id, require_artifact=False)

    assert report["hypothesis"] == _HYP
    assert report["evidence"] == {
        "claims": 2,
        "papers": 1,
        "relations": {"refutes": 1, "supports": 1},
    }
    assert report["matrix"]["contradiction"] == 1
    (pair,) = report["contradictions"]
    assert {pair["a"]["claim_id"], pair["b"]["claim_id"]} == {supports, refutes}
    assert pair["a"]["citation_token"].startswith("c")
    assert report["citations"]["ok"] is True
    assert report["citations"]["claims"] == 2

    text = render_markdown(report)
    assert text.startswith(f"# {_HYP}")
    assert "## Contradictions (1)" in text
    assert "citecheck: ok" in text
    assert pair["a"]["citation_token"] in text


def test_the_report_refuses_unknown_and_wrong_ids(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError, match="unknown hypothesis"):
        investigate(kernel, "missing", require_artifact=False)

    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    with pytest.raises(ValidationError, match="not a hypothesis"):
        investigate(kernel, claim_id, require_artifact=False)


def test_the_falsification_block_is_rendered_and_validated(kernel: SqliteKernel) -> None:
    hypothesis_id, _, refutes = _corpus(kernel)
    falsification = {
        "counterexamples": [
            {
                "claim_id": refutes,
                "citation_token": "c000000000000",
                "text": "ROCK inhibition does not raise phagocytosis",
                "relation": "refutes",
                "justification": "the null result contradicts the hypothesis",
            }
        ],
        "limitation": "only in vitro",
        "test": "repeat the dose in vivo",
    }

    report = investigate(kernel, hypothesis_id, falsification=falsification, require_artifact=False)

    assert report["falsification"]["limitation"] == "only in vitro"
    text = render_markdown(report)
    assert "Counterexample" in text
    assert "Boundary: only in vitro" in text
    assert "Test: repeat the dose in vivo" in text

    with pytest.raises(ValidationError, match="non-empty test"):
        investigate(
            kernel,
            hypothesis_id,
            falsification={"counterexamples": []},
            require_artifact=False,
        )


def test_a_hypothesis_without_evidence_fails_the_citation_check(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, _HYP, session_id="s1")

    report = investigate(kernel, hypothesis_id, require_artifact=False)

    assert report["citations"]["ok"] is False
    assert "the hypothesis cites no evidence" in report["citations"]["problems"]
    assert "citecheck: FAILED" in render_markdown(report)


def test_the_investigate_command_writes_markdown_and_exits_on_the_check(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "lise.db"
    with SqliteKernel(db) as kernel:
        hypothesis_id, _, _ = _corpus(kernel)
    out = tmp_path / "report.md"

    code = main(
        [
            "investigate",
            "--db",
            str(db),
            "--hypothesis",
            hypothesis_id,
            "--no-require-artifacts",
            "--out",
            str(out),
        ]
    )

    assert code == 0
    text = out.read_text(encoding="utf-8")
    assert text.startswith(f"# {_HYP}")
    assert text == capsys.readouterr().out


def test_the_investigate_command_returns_one_on_a_failed_check(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "lise.db"
    with SqliteKernel(db) as kernel:
        hypothesis_id = create_hypothesis(kernel, _HYP, session_id="s1")

    code = main(
        [
            "investigate",
            "--db",
            str(db),
            "--hypothesis",
            hypothesis_id,
            "--no-require-artifacts",
            "--json",
        ]
    )

    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["citations"]["ok"] is False

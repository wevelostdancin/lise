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


def _claim(
    paper_id: str,
    text: str = "ROCK inhibition raises phagocytosis",
    facets: dict[str, str] | None = None,
) -> Claim:
    return Claim(
        text=text,
        paper_id=paper_id,
        locator="p.3:fig2",
        quote=_QUOTE,
        quote_offsets=(0, len(_QUOTE)),
        facets=dict(facets if facets is not None else _FACETS),
    )


def _corpus(kernel: SqliteKernel) -> tuple[str, str, str]:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    supports = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    refutes = attach_claim(
        kernel,
        _claim(
            paper_id,
            text="ROCK inhibition does not raise phagocytosis",
            facets={**_FACETS, "direction": "decrease"},
        ),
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


def _closed_corpus_with_artifact(tmp_path):
    import gzip

    from lise.artifacts import FileArtifactStore
    from lise.service import update_hypothesis

    text = "ROCK inhibition raised phagocytosis in RPE cells. The effect was dose dependent."
    quote = text[:35]
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    kernel = SqliteKernel(tmp_path / "lise.db")
    paper_id = attach_paper(
        kernel, _paper(), session_id="s1", artifact_text=text, artifact_store=artifacts
    )
    claim_id = attach_claim(
        kernel,
        Claim(
            text="ROCK inhibition raises phagocytosis",
            paper_id=paper_id,
            locator="p.3:fig2",
            quote=quote,
            quote_offsets=(0, len(quote)),
            facets=dict(_FACETS),
        ),
        session_id="s1",
        artifact_store=artifacts,
    )
    hypothesis_id = create_hypothesis(kernel, _HYP, session_id="s1")
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        relation="supports",
        justification="the measured increase",
        session_id="s1",
    )
    update_hypothesis(kernel, hypothesis_id, status="supported", session_id="s1")
    sha = str(kernel.corpus().get(paper_id).payload.get("artifact_sha256"))
    path = artifacts.root / sha[:2] / f"{sha}.txt.gz"
    path.write_bytes(gzip.compress(("X" + text[1:]).encode("utf-8")))
    return kernel, artifacts, hypothesis_id


def test_investigate_separates_the_recorded_status_from_a_live_failure(tmp_path) -> None:
    kernel, artifacts, hypothesis_id = _closed_corpus_with_artifact(tmp_path)
    try:
        report = investigate(kernel, hypothesis_id, artifact_store=artifacts)
    finally:
        kernel.close()

    assert report["status"] == "supported"
    assert report["citations"]["ok"] is False
    live = report["evidence_status"]
    assert live["recorded"] == "supported"
    assert live["live"] == "failed"
    assert live["edges"] == 1
    assert live["problems"] >= 1
    assert live["artifacts_checked"] is True
    assert "live: failed" in render_markdown(report)


def test_investigate_without_artifacts_calls_the_live_verdict_unchecked(
    kernel: SqliteKernel,
) -> None:
    hypothesis_id = create_hypothesis(kernel, _HYP, session_id="s1")
    report = investigate(kernel, hypothesis_id)

    assert report["evidence_status"]["recorded"] == "open"
    assert report["evidence_status"]["live"] == "unchecked"
    assert report["evidence_status"]["artifacts_checked"] is False


def test_show_names_the_recorded_status_and_the_live_failure(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    kernel, artifacts, hypothesis_id = _closed_corpus_with_artifact(tmp_path)
    db = tmp_path / "lise.db"
    kernel.close()

    code = main(["show", "--db", str(db), hypothesis_id, "--artifacts", str(artifacts.root)])

    assert code == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["payload"]["status"] == "supported"
    assert shown["evidence_status"]["recorded"] == "supported"
    assert shown["evidence_status"]["live"] == "failed"


def test_show_without_artifacts_says_the_live_verdict_is_unchecked(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    kernel, _artifacts, hypothesis_id = _closed_corpus_with_artifact(tmp_path)
    db = tmp_path / "lise.db"
    kernel.close()

    code = main(["show", "--db", str(db), hypothesis_id])

    assert code == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["evidence_status"]["live"] == "unchecked"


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


def test_the_report_names_a_divergence_and_its_axis(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    facets = {
        "system": "mice",
        "intervention": "ketogenic diet",
        "outcome": "tumour growth",
        "outcome_class": "tumor_burden",
        "study_type": "in_vivo",
    }
    first = attach_claim(
        kernel,
        _claim(
            paper_id,
            "KD slowed growth at day 20",
            {**facets, "direction": "decrease", "timepoint": "day 20"},
        ),
        session_id="s1",
        require_artifact=False,
    )
    second = attach_claim(
        kernel,
        _claim(
            paper_id,
            "KD did not slow growth at the endpoint",
            {**facets, "direction": "no_effect", "timepoint": "endpoint"},
        ),
        session_id="s1",
        require_artifact=False,
    )
    hypothesis_id = create_hypothesis(kernel, "KD slows growth", session_id="s1")
    for claim_id in (first, second):
        add_evidence(
            kernel,
            hypothesis_id,
            claim_id,
            relation="supports",
            justification="the measured direction",
            session_id="s1",
        )

    report = investigate(kernel, hypothesis_id, require_artifact=False)

    (pair,) = report["conditional_divergences"]
    assert pair["axes"] == ["timepoint"]
    text = render_markdown(report)
    assert "## Conditional divergences (1)" in text
    assert "Explained by: timepoint" in text

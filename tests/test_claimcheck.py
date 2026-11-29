"""The claim-verifier seam: does a stored claim follow from its own quote?

The deterministic gates already prove the quote reads at its offsets. This seam
answers the next question — whether the claim says what the quote says — and it
answers read-only: a verdict is a question to a researcher, not an edge.
"""

from __future__ import annotations

import json

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.claimcheck import (
    CLAIM_CHECK_BATCH_PROMPT_VERSION,
    CLAIM_CHECK_BATCH_SYSTEM_PROMPT,
    CLAIM_CHECK_PROMPT_VERSION,
    CLAIM_CHECK_SYSTEM_PROMPT,
    VERDICTS,
    build_claim_batch_prompt,
    check_claim,
    check_paper,
    check_paper_batch,
    parse_claim_batch,
    parse_claim_check,
    prepare_claim_check,
)
from lise.cli import main
from lise.extractor import RawExtraction
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper, ValidationError
from lise.service import attach_claim, attach_paper

TEXT = (
    "ROCK inhibition raised phagocytosis in RPE cells.\n"
    "No toxicity was observed at the tested dose.\n"
)
QUOTE = "ROCK inhibition raised phagocytosis in RPE cells"
FACETS = {
    "system": "RPE cells",
    "intervention": "ROCK inhibition",
    "outcome": "phagocytosis",
    "direction": "increase",
    "study_type": "in_vitro",
}


class FakeClient:
    def __init__(self, payload: object) -> None:
        self.payload = payload
        self.prompts: list[str] = []

    def complete(self, prompt: object) -> RawExtraction:
        self.prompts.append(str(getattr(prompt, "text", "")))
        return RawExtraction(raw_json=json.dumps(self.payload), model="verifier")


def _paper(kernel: SqliteKernel, artifacts: InMemoryArtifactStore, pmid: str = "pmid-1") -> str:
    return attach_paper(
        kernel,
        Paper(title="ROCK and phagocytosis", authors=("Doe J",), year=2026, pmid=pmid),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=TEXT,
    )


def _claim(
    kernel: SqliteKernel,
    paper_id: str,
    artifacts: InMemoryArtifactStore,
    *,
    text: str,
    quote: str = QUOTE,
) -> str:
    start = TEXT.index(quote)
    return attach_claim(
        kernel,
        Claim(
            text=text,
            paper_id=paper_id,
            locator="p.3:fig2",
            quote=quote,
            quote_offsets=(start, start + len(quote)),
            facets=dict(FACETS),
        ),
        session_id="s1",
        artifact_store=artifacts,
    )


def test_the_prompt_carries_the_claim_and_its_quote_only(kernel: SqliteKernel) -> None:
    artifacts = InMemoryArtifactStore()
    paper_id = _paper(kernel, artifacts)
    claim_id = _claim(kernel, paper_id, artifacts, text="ROCK inhibition raises phagocytosis")
    call = prepare_claim_check(kernel, claim_id)

    assert call.prompt.prompt_version == CLAIM_CHECK_PROMPT_VERSION
    assert call.prompt.messages[0]["content"] == CLAIM_CHECK_SYSTEM_PROMPT
    assert "ROCK inhibition raises phagocytosis" in call.prompt.text
    assert QUOTE in call.prompt.text
    assert "system=RPE cells" not in call.prompt.text
    assert "relation" not in call.prompt.text


@pytest.mark.parametrize(
    ("raw", "pattern"),
    [
        ("not json", "not valid JSON"),
        ("[]", "must be a JSON object"),
        ({"verdict": "follows", "reason": "x", "mood": "ok"}, "unknown claim check key"),
        ({"verdict": "probably", "reason": "x"}, "unknown verdict"),
        ({"verdict": "overstates", "reason": "  "}, "needs a reason"),
    ],
)
def test_parse_refuses_bad_answers(raw: object, pattern: str) -> None:
    with pytest.raises(ValidationError, match=pattern):
        parse_claim_check(json.dumps(raw) if not isinstance(raw, str) else raw)


def test_parse_accepts_every_closed_verdict() -> None:
    for verdict in VERDICTS:
        reason = "one sentence"
        assert (
            parse_claim_check(json.dumps({"verdict": verdict, "reason": reason})).verdict == verdict
        )


def test_check_claim_reports_without_writing(kernel: SqliteKernel) -> None:
    artifacts = InMemoryArtifactStore()
    paper_id = _paper(kernel, artifacts)
    claim_id = _claim(kernel, paper_id, artifacts, text="ROCK inhibition raises phagocytosis")
    before_links = len(kernel.corpus().links_of(claim_id))

    report = check_claim(
        kernel,
        claim_id,
        FakeClient({"verdict": "follows", "reason": "the quote states the increase"}),
    )

    assert report["claim_id"] == claim_id
    assert report["verdict"] == "follows"
    assert report["reason"] == "the quote states the increase"
    assert report["citation_token"]
    assert len(kernel.corpus().links_of(claim_id)) == before_links


def test_check_paper_counts_every_verdict(kernel: SqliteKernel) -> None:
    artifacts = InMemoryArtifactStore()
    paper_id = _paper(kernel, artifacts)
    _claim(kernel, paper_id, artifacts, text="ROCK inhibition raises phagocytosis")
    _claim(
        kernel,
        paper_id,
        artifacts,
        text="ROCK inhibition prevents phagocytosis",
        quote="No toxicity was observed at the tested dose",
    )
    client = FakeClient({"verdict": "overstates", "reason": "the quote is about toxicity"})

    report = check_paper(kernel, paper_id, client)

    assert report["paper_id"] == paper_id
    assert report["claims"] == 2
    assert report["verdicts"]["overstates"] == 2
    assert report["rejected"] == 2
    assert len(client.prompts) == 2


def test_a_summary_claim_is_reported_but_not_rejected(kernel: SqliteKernel) -> None:
    artifacts = InMemoryArtifactStore()
    paper_id = _paper(kernel, artifacts)
    _claim(kernel, paper_id, artifacts, text="ROCK inhibition raises phagocytosis")

    report = check_paper(
        kernel,
        paper_id,
        FakeClient(
            {"verdict": "summary", "reason": "the quote is one part of the review's conclusion"}
        ),
    )

    assert report["verdicts"]["summary"] == 1
    assert report["rejected"] == 0


def test_check_paper_of_an_empty_paper_is_zero_not_an_error(kernel: SqliteKernel) -> None:
    artifacts = InMemoryArtifactStore()
    paper_id = _paper(kernel, artifacts)
    report = check_paper(kernel, paper_id, FakeClient({"verdict": "follows", "reason": "x"}))

    assert report["claims"] == 0
    assert report["rejected"] == 0


def test_check_refuses_unknown_or_wrong_ids(kernel: SqliteKernel) -> None:
    class NoCall:
        def complete(self, prompt: object) -> RawExtraction:  # pragma: no cover
            raise AssertionError("the model must not be called")

    with pytest.raises(ValidationError, match="unknown claim"):
        check_claim(kernel, "missing", NoCall())

    artifacts = InMemoryArtifactStore()
    paper_id = _paper(kernel, artifacts)
    with pytest.raises(ValidationError, match="not a claim"):
        check_claim(kernel, paper_id, NoCall())
    with pytest.raises(ValidationError, match="unknown paper"):
        check_paper(kernel, "missing", NoCall())
    with pytest.raises(ValidationError, match="not a paper"):
        claim_id = _claim(kernel, paper_id, artifacts, text="ROCK inhibition raises phagocytosis")
        check_paper(kernel, claim_id, NoCall())


def test_the_verify_claims_command_prints_the_report(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "lise.db"
    with SqliteKernel(db) as kernel:
        artifacts = InMemoryArtifactStore()
        paper_id = _paper(kernel, artifacts)
        _claim(
            kernel,
            paper_id,
            artifacts,
            text="ROCK inhibition prevents phagocytosis",
            quote="No toxicity was observed at the tested dose",
        )
    payload = {"verdict": "unsupported", "reason": "the quote reports toxicity, not phagocytosis"}
    monkeypatch.setattr("lise.cli._build_llm_client", lambda args, cache: FakeClient(payload))

    code = main(
        [
            "verify-claims",
            "--db",
            str(db),
            "--paper",
            paper_id,
            "--model",
            "fake-model",
            "--cache",
            str(tmp_path / "cache.db"),
        ]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["claims"] == 1
    assert report["verdicts"]["unsupported"] == 1
    assert report["results"][0]["verdict"] == "unsupported"


# --- batch verification: one call per paper --------------------------------


def _entries() -> list[dict[str, object]]:
    return [
        {
            "claim_id": "c1",
            "paper_id": "p1",
            "text": "ROCK raises phagocytosis",
            "quote": QUOTE,
        },
        {
            "claim_id": "c2",
            "paper_id": "p1",
            "text": "ROCK prevents it",
            "quote": "No toxicity was observed",
        },
    ]


def test_the_batch_prompt_numbers_every_claim_and_quote() -> None:
    prompt = build_claim_batch_prompt(_entries())

    assert prompt.prompt_version == CLAIM_CHECK_BATCH_PROMPT_VERSION
    assert prompt.messages[0]["content"] == CLAIM_CHECK_BATCH_SYSTEM_PROMPT
    assert "Claim 1: ROCK raises phagocytosis" in prompt.text
    assert f"Quote 1: {QUOTE}" in prompt.text
    assert "Claim 2: ROCK prevents it" in prompt.text
    assert "Quote 2: No toxicity was observed" in prompt.text
    for verdict in VERDICTS:
        assert verdict in prompt.messages[0]["content"]


def test_a_batch_prompt_needs_claims_and_both_halves() -> None:
    with pytest.raises(ValidationError, match="at least one claim"):
        build_claim_batch_prompt([])
    with pytest.raises(ValidationError, match="non-empty claim"):
        build_claim_batch_prompt([{"text": "", "quote": QUOTE}])
    with pytest.raises(ValidationError, match="non-empty quote"):
        build_claim_batch_prompt([{"text": "x", "quote": " "}])


def test_parse_batch_orders_the_answers_by_index() -> None:
    raw = json.dumps(
        {
            "verdicts": [
                {"index": 2, "verdict": "follows", "reason": ""},
                {"index": 1, "verdict": "overstates", "reason": "weaker"},
            ]
        }
    )

    answers = parse_claim_batch(raw, 2)

    assert [answer.verdict for answer in answers] == ["overstates", "follows"]


@pytest.mark.parametrize(
    ("payload", "pattern"),
    [
        ({"verdicts": [{"index": 1, "verdict": "follows", "reason": ""}]}, "missing batch index"),
        (
            {
                "verdicts": [
                    {"index": 1, "verdict": "follows", "reason": ""},
                    {"index": 1, "verdict": "follows", "reason": ""},
                ]
            },
            "duplicate batch index",
        ),
        (
            {
                "verdicts": [
                    {"index": 1, "verdict": "follows", "reason": ""},
                    {"index": 3, "verdict": "follows", "reason": ""},
                ]
            },
            "out of range",
        ),
        (
            {
                "verdicts": [
                    {"index": 1, "verdict": "follows", "reason": ""},
                    {"index": 2, "verdict": "probably", "reason": "x"},
                ]
            },
            "unknown verdict",
        ),
        (
            {
                "verdicts": [
                    {"index": 1, "verdict": "follows", "reason": ""},
                    {"index": 2, "verdict": "overstates", "reason": " "},
                ]
            },
            "needs a reason",
        ),
        (
            {
                "verdicts": [
                    {"index": 1, "verdict": "follows", "reason": "", "mood": "ok"},
                    {"index": 2, "verdict": "follows", "reason": ""},
                ]
            },
            "unknown claim check key",
        ),
        ({"verdicts": [], "extra": 1}, "unknown batch key"),
        ({"verdicts": "no"}, "must be a list"),
    ],
)
def test_parse_batch_refuses_incomplete_or_malformed_answers(payload: object, pattern: str) -> None:
    with pytest.raises(ValidationError, match=pattern):
        parse_claim_batch(json.dumps(payload), 2)


def test_one_batch_call_covers_every_claim(kernel: SqliteKernel) -> None:
    artifacts = InMemoryArtifactStore()
    paper_id = _paper(kernel, artifacts)
    first = _claim(kernel, paper_id, artifacts, text="ROCK inhibition raises phagocytosis")
    second = _claim(
        kernel,
        paper_id,
        artifacts,
        text="ROCK inhibition prevents phagocytosis",
        quote="No toxicity was observed at the tested dose",
    )
    client = FakeClient(
        {
            "verdicts": [
                {"index": 1, "verdict": "follows", "reason": ""},
                {
                    "index": 2,
                    "verdict": "overstates",
                    "reason": "the quote is about toxicity",
                },
            ]
        }
    )

    report = check_paper_batch(kernel, paper_id, client)

    assert len(client.prompts) == 1
    assert report["claims"] == 2
    assert report["verdicts"] == {
        "follows": 1,
        "overstates": 1,
        "unsupported": 0,
        "summary": 0,
    }
    assert report["rejected"] == 1
    assert [row["claim_id"] for row in report["results"]] == [first, second]
    assert report["results"][1]["reason"] == "the quote is about toxicity"


def test_a_batch_of_an_empty_paper_is_zero_and_never_calls(kernel: SqliteKernel) -> None:
    artifacts = InMemoryArtifactStore()
    paper_id = _paper(kernel, artifacts)

    class NoCall:
        def complete(self, prompt: object) -> RawExtraction:  # pragma: no cover
            raise AssertionError("the model must not be called")

    report = check_paper_batch(kernel, paper_id, NoCall())

    assert report["claims"] == 0
    assert report["rejected"] == 0
    assert report["results"] == []
    with pytest.raises(ValidationError, match="unknown paper"):
        check_paper_batch(kernel, "missing", NoCall())


def test_the_verify_claims_command_can_batch_one_paper(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "lise.db"
    with SqliteKernel(db) as kernel:
        artifacts = InMemoryArtifactStore()
        paper_id = _paper(kernel, artifacts)
        _claim(
            kernel,
            paper_id,
            artifacts,
            text="ROCK inhibition prevents phagocytosis",
            quote="No toxicity was observed at the tested dose",
        )
    payload = {
        "verdicts": [
            {
                "index": 1,
                "verdict": "unsupported",
                "reason": "the quote reports toxicity, not phagocytosis",
            }
        ]
    }
    client = FakeClient(payload)
    monkeypatch.setattr("lise.cli._build_llm_client", lambda args, cache: client)

    code = main(
        [
            "verify-claims",
            "--db",
            str(db),
            "--paper",
            paper_id,
            "--model",
            "fake-model",
            "--cache",
            str(tmp_path / "cache.db"),
            "--batch",
        ]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "batch"
    assert report["claims"] == 1
    assert report["verdicts"]["unsupported"] == 1
    assert len(client.prompts) == 1

"""The selection seam: choose claims of one paper, link them as evidence."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.cli import main
from lise.extractor import RawExtraction
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper, ValidationError
from lise.select import (
    PROMPT_VERSION,
    SELECTION_SYSTEM_PROMPT,
    SELECTION_USER_TEMPLATE,
    Selection,
    apply_selection,
    build_selection_prompt,
    parse_selection,
    select_for_paper,
)
from lise.service import attach_claim, attach_paper, create_hypothesis

TEXT = (
    "ROCK inhibition raised phagocytosis in RPE cells.\n"
    "No toxicity was observed at the tested dose.\n"
)
POSITIVE = "ROCK inhibition raised phagocytosis"
NULL = "No toxicity was observed"
FACETS = {
    "system": "RPE cells",
    "intervention": "ROCK inhibition",
    "outcome": "phagocytosis",
    "direction": "increase",
    "study_type": "in_vitro",
}


class FakeClient:
    """A transport stub: records the prompt and returns one canned answer."""

    def __init__(self, payload: object) -> None:
        self.payload = payload
        self.prompts: list[str] = []

    def complete(self, prompt: object) -> RawExtraction:
        self.prompts.append(str(getattr(prompt, "text", "")))
        return RawExtraction(raw_json=json.dumps(self.payload), model="fake-model")


def _setup(kernel: SqliteKernel):
    artifacts = InMemoryArtifactStore()
    paper_id = attach_paper(
        kernel,
        Paper(title="ROCK and phagocytosis", authors=("Doe J",), year=2026, pmid="pmid-1"),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=TEXT,
    )

    def claim(quote: str, text: str, facets: dict[str, str]) -> str:
        start = TEXT.index(quote)
        return attach_claim(
            kernel,
            Claim(
                text=text,
                paper_id=paper_id,
                locator="p. 1",
                quote=quote,
                quote_offsets=(start, start + len(quote)),
                facets=facets,
            ),
            session_id="s1",
            artifact_store=artifacts,
        )

    positive = claim(POSITIVE, "ROCK inhibition raises phagocytosis", FACETS)
    null = claim(
        NULL,
        "No toxicity at the tested dose",
        {"outcome": "toxicity", "direction": "no_effect", "study_type": "in_vitro"},
    )
    hypothesis = create_hypothesis(
        kernel, "Does ROCK inhibition raise phagocytosis?", session_id="s1"
    )
    return paper_id, positive, null, hypothesis


def _shown(kernel: SqliteKernel, paper_id: str) -> list[dict[str, object]]:
    return [
        {
            "id": entity.id,
            "text": entity.payload.get("text", ""),
            "quote": entity.payload.get("quote", ""),
            "facets": entity.payload.get("facets") or {},
        }
        for entity in kernel.corpus().claims_of(paper_id)
    ]


def test_the_selection_prompt_shows_the_question_and_the_claims(kernel: SqliteKernel) -> None:
    paper_id, positive, null, _ = _setup(kernel)
    claims = _shown(kernel, paper_id)

    prompt = build_selection_prompt(paper_id, "Does ROCK inhibition raise phagocytosis?", claims)

    assert "Does ROCK inhibition raise phagocytosis?" in prompt.text
    assert "[0]" in prompt.text and "[1]" in prompt.text
    assert POSITIVE in prompt.text and NULL in prompt.text
    assert "direction=increase" in prompt.text
    # The two ids are distinct, so an index can be resolved back to a claim.
    assert positive != null
    assert prompt.messages[0]["content"] == SELECTION_SYSTEM_PROMPT
    assert prompt.prompt_version == PROMPT_VERSION
    expected = hashlib.sha256(
        (
            SELECTION_SYSTEM_PROMPT
            + "\n"
            + SELECTION_USER_TEMPLATE
            + "\n"
            + json.dumps({"type": "json_object"}, sort_keys=True)
        ).encode()
    ).hexdigest()[:12]
    assert expected == PROMPT_VERSION


def test_the_prompt_refuses_an_empty_question_or_no_claims(kernel: SqliteKernel) -> None:
    paper_id, _, _, _ = _setup(kernel)
    claims = _shown(kernel, paper_id)
    with pytest.raises(ValidationError, match="question"):
        build_selection_prompt(paper_id, "   ", claims)
    with pytest.raises(ValidationError, match="at least one claim"):
        build_selection_prompt(paper_id, "Any question", ())


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        ("not json", "not valid JSON"),
        ({"answers": []}, "unknown selection key"),
        ({"selections": "nope"}, "must be a list"),
        ({"selections": [{"index": 9, "relation": "supports", "justification": "x"}]}, "outside"),
        (
            {
                "selections": [
                    {"index": 0, "relation": "supports", "justification": "x"},
                    {"index": 0, "relation": "refutes", "justification": "y"},
                ]
            },
            "twice",
        ),
        ({"selections": [{"index": 0, "relation": "maybe", "justification": "x"}]}, "relation"),
        (
            {"selections": [{"index": 0, "relation": "supports", "justification": " "}]},
            "justification",
        ),
        (
            {"selections": [{"index": True, "relation": "supports", "justification": "x"}]},
            "integer",
        ),
        (
            {
                "selections": [
                    {"index": 0, "relation": "supports", "justification": "x", "why": "y"}
                ]
            },
            "field",
        ),
    ],
)
def test_parse_refuses_a_hallucinated_or_malformed_answer(
    kernel: SqliteKernel, payload: object, match: str
) -> None:
    paper_id, _, _, _ = _setup(kernel)
    claims = _shown(kernel, paper_id)
    with pytest.raises(ValidationError, match=match):
        parse_selection(payload if isinstance(payload, str) else json.dumps(payload), claims)


def test_an_empty_selection_is_a_valid_answer(kernel: SqliteKernel) -> None:
    paper_id, _, _, _ = _setup(kernel)
    claims = _shown(kernel, paper_id)
    assert parse_selection('{"selections": []}', claims) == ()


def test_select_maps_indices_back_to_claim_ids(kernel: SqliteKernel) -> None:
    paper_id, positive, null, _ = _setup(kernel)
    claims = _shown(kernel, paper_id)
    client = FakeClient(
        {
            "selections": [
                {"index": 0, "relation": "supports", "justification": "the effect is stated"},
                {"index": 1, "relation": "neutral", "justification": "bounds the safety claim"},
            ]
        }
    )

    selected = select_for_paper(
        client, paper_id, "Does ROCK inhibition raise phagocytosis?", claims
    )

    assert [item.claim_id for item in selected] == [positive, null]
    assert [item.relation for item in selected] == ["supports", "neutral"]
    assert len(client.prompts) == 1


def test_apply_selection_links_evidence_and_writes_no_claim(kernel: SqliteKernel) -> None:
    _, positive, _, hypothesis = _setup(kernel)
    before = kernel.corpus().count(kind="claim")

    written = apply_selection(
        kernel,
        hypothesis,
        (Selection(claim_id=positive, relation="supports", justification="states the effect"),),
        session_id="s1",
    )

    assert written == [positive]
    assert kernel.corpus().count(kind="claim") == before
    links = kernel.corpus().links_of(hypothesis, rel="supports")
    assert [link.dst_id for link in links] == [positive]
    assert links[0].justification == "states the effect"


def test_apply_selection_refuses_a_claim_that_does_not_exist(kernel: SqliteKernel) -> None:
    _, _, _, hypothesis = _setup(kernel)
    with pytest.raises(ValidationError, match="not a claim"):
        apply_selection(
            kernel,
            hypothesis,
            (Selection(claim_id="nope", relation="supports", justification="x"),),
            session_id="s1",
        )


def test_cli_select_evidence_links_the_chosen_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "lise.db"
    with SqliteKernel(db) as kernel:
        paper_id, _, null, hypothesis = _setup(kernel)
    fake = FakeClient(
        {"selections": [{"index": 1, "relation": "refutes", "justification": "a null result"}]}
    )
    monkeypatch.setattr("lise.cli._build_llm_client", lambda args, cache: fake)

    code = main(
        [
            "select-evidence",
            "--db",
            str(db),
            "--hypothesis",
            hypothesis,
            "--paper",
            paper_id,
            "--session",
            "s1",
            "--model",
            "fake-model",
            "--cache",
            str(tmp_path / "cache.db"),
        ]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["selected"] == [null]
    assert report["relations"] == {null: "refutes"}
    assert report["claims_shown"] == 2
    with SqliteKernel(db) as kernel:
        links = kernel.corpus().links_of(hypothesis, rel="refutes")
        assert [link.dst_id for link in links] == [null]

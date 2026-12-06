"""14.A — the question object is readable over HTTP."""

from __future__ import annotations

from typing import Any

from lise.models import Paper
from lise.questions import append_answer, create_question
from lise.service import attach_paper
from lise_web.services import WebServices


def _state(services: WebServices) -> tuple[str, list[dict[str, Any]]]:
    paper_id = attach_paper(
        services.store,
        Paper(title="Question paper", authors=("Doe J",), year=2024, pmid="pmid-question-api"),
        session_id="s",
    )
    payload = services.store.corpus().get(paper_id).payload
    state = [
        {
            "paper_id": paper_id,
            "retracted": bool(payload.get("is_retracted", False)),
            "allowed_use": str(payload.get("allowed_use") or "unknown"),
        }
    ]
    return paper_id, state


def _config() -> dict[str, Any]:
    return {"model": "m1", "prompt_version": "v1", "seed": "7", "temperature": 0.2}


def test_question_endpoints_list_show_and_diff(client: Any, services: WebServices) -> None:
    question_id = create_question(services.store, "Does X reduce Y?")
    _, state = _state(services)
    for summary in ("a", "b"):
        append_answer(
            services.store,
            question_id,
            answer={"summary": summary},
            corpus_state=state,
            config_state=_config(),
        )

    listed = client.get("/api/questions").json()
    assert [row["id"] for row in listed] == [question_id]
    assert client.get(f"/api/questions/{question_id}").json()["text"] == "Does X reduce Y?"
    assert client.get("/api/questions/unknown").status_code == 404

    diff = client.get(f"/api/questions/{question_id}/diff?from=1&to=2").json()
    assert diff["answer_changed"] is True
    assert client.get(f"/api/questions/{question_id}/diff?from=2&to=1").status_code == 400


def test_question_diff_distinguishes_unknown_question_from_unknown_version(
    client: Any, services: WebServices
) -> None:
    question_id = create_question(services.store, "Does X reduce Y?")
    _, state = _state(services)
    append_answer(
        services.store,
        question_id,
        answer={"summary": "a"},
        corpus_state=state,
        config_state=_config(),
    )
    assert client.get("/api/questions/ghost/diff?from=1&to=2").status_code == 404
    assert client.get(f"/api/questions/{question_id}/diff?from=1&to=9").status_code == 400

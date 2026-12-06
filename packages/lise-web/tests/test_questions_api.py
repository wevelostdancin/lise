"""14.A — the question object is readable over HTTP."""

from __future__ import annotations

from typing import Any

from lise.questions import append_answer, create_question
from lise_web.services import WebServices


def test_question_endpoints_list_show_and_diff(client: Any, services: WebServices) -> None:
    question_id = create_question(services.store, "Does X reduce Y?")
    state = [{"paper_id": "paper-a", "retracted": False, "allowed_use": "open"}]
    config = {"model": "m1", "prompt_version": "v1", "seed": "7", "temperature": 0.2}
    for summary in ("a", "b"):
        append_answer(
            services.store,
            question_id,
            answer={"summary": summary},
            corpus_state=state,
            config_state=config,
        )

    listed = client.get("/api/questions").json()
    assert [row["id"] for row in listed] == [question_id]
    assert client.get(f"/api/questions/{question_id}").json()["text"] == "Does X reduce Y?"
    assert client.get("/api/questions/unknown").status_code == 404

    diff = client.get(f"/api/questions/{question_id}/diff?from=1&to=2").json()
    assert diff["answer_changed"] is True
    assert client.get(f"/api/questions/{question_id}/diff?from=2&to=1").status_code == 400

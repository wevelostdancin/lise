"""The research loop closes: a hypothesis moves only with its evidence.

A supported or refuted hypothesis is a claim about the world, and the corpus
rule is that every such claim names what decided it. These tests pin that rule,
the links it writes, the audit trail, and the inventory the agent reads before
proposing another experiment.
"""

from __future__ import annotations

import pytest

from atlas.kernel import SqliteKernel
from atlas.models import ValidationError
from atlas.runs import SqliteRunRegistry
from atlas.service import (
    REL_HYPOTHESIS_EVIDENCE,
    attach_entity,
    list_entities,
    update_hypothesis,
)
from atlas.store import SqliteCorpusStore
from atlas.tools.base import ToolDispatcher, ToolRegistry
from atlas.tools.corpus import CorpusTools


def _hypothesis(kernel: SqliteKernel, text: str = "Drought raises ABA") -> str:
    return attach_entity(kernel, "hypothesis", {"text": text}, session_id="s1")


def _note(kernel: SqliteKernel) -> str:
    return attach_entity(
        kernel,
        "experiment_note",
        {"text": "ABA rose 3.1x (p=0.004)", "run_id": "run-1"},
        session_id="s1",
    )


def _statistics() -> dict[str, object]:
    return {
        "test": "Welch t-test",
        "n": 12,
        "effect_size": -1.8,
        "p_value": 0.004,
        "padj": 0.012,
        "confounders_checked": ["batch"],
        "negative_control": "shuffled labels gave no enrichment",
    }


def test_a_hypothesis_moves_only_with_evidence(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = _hypothesis(kernel)
    note = _note(kernel)

    result = update_hypothesis(
        kernel,
        hypothesis,
        status="supported",
        evidence_ids=[note],
        note="the drought arm showed the expected induction",
        statistics=_statistics(),
        session_id="s1",
    )

    assert result["status"] == "supported"
    assert result["evidence"] == [{"id": note, "kind": "experiment_note"}]
    stored = store.get(hypothesis)
    assert stored is not None
    assert stored.payload["status"] == "supported"
    assert stored.payload["note"].startswith("the drought arm")
    assert note in stored.payload["links"]


def _notebook_note(
    kernel: SqliteKernel,
    *,
    clean: bool,
    artifact_path: str = "",
    run_id: str = "nb-1",
) -> str:
    parts = ["notebook lab.ipynb: ran 1 code cell(s)"]
    if clean:
        parts.append("clean run (restart & run all)")
    parts.append("stdout: 0.42")
    payload: dict[str, object] = {"text": "; ".join(parts), "run_id": run_id}
    if artifact_path:
        payload["artifact_path"] = artifact_path
    return attach_entity(kernel, "experiment_note", payload, session_id="s1")


def test_a_notebook_note_needs_a_clean_run_to_close(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = _hypothesis(kernel)
    stale = _notebook_note(kernel, clean=False)

    with pytest.raises(ValidationError, match="notebook_verify"):
        update_hypothesis(
            kernel,
            hypothesis,
            status="supported",
            evidence_ids=[stale],
            statistics=_statistics(),
            session_id="s1",
        )

    stored = store.get(hypothesis)
    assert stored is not None and stored.payload["status"] == "open"

    clean = _notebook_note(kernel, clean=True, run_id="nb-2")
    result = update_hypothesis(
        kernel,
        hypothesis,
        status="supported",
        evidence_ids=[clean],
        statistics=_statistics(),
        session_id="s1",
    )

    assert result["status"] == "supported"
    # The closure invalidated the critic's verdict: a fresh review is required.
    assert kernel.get_fact("s1", "critic_review") == {"reviewed": False, "verdict": "stale"}


def test_a_notebook_algorithm_needs_its_clean_run_note(kernel: SqliteKernel) -> None:
    hypothesis = _hypothesis(kernel)
    algorithm = attach_entity(
        kernel,
        "algorithm",
        {
            "name": "lab",
            "description": "notebook lab.ipynb",
            "session_id": "s1",
            "artifact_path": "art-1",
            "sha256": "a" * 64,
        },
        session_id="s1",
    )

    with pytest.raises(ValidationError, match="notebook_verify"):
        update_hypothesis(
            kernel,
            hypothesis,
            status="refuted",
            evidence_ids=[algorithm],
            statistics=_statistics(),
            session_id="s1",
        )

    # A clean run of ANOTHER notebook is not the proof of this artifact.
    other = _notebook_note(kernel, clean=True, artifact_path="art-2", run_id="nb-2")
    with pytest.raises(ValidationError, match="notebook_verify"):
        update_hypothesis(
            kernel,
            hypothesis,
            status="refuted",
            evidence_ids=[algorithm, other],
            statistics=_statistics(),
            session_id="s1",
        )

    note = _notebook_note(kernel, clean=True, artifact_path="art-1", run_id="nb-3")
    result = update_hypothesis(
        kernel,
        hypothesis,
        status="refuted",
        evidence_ids=[algorithm, note],
        statistics=_statistics(),
        session_id="s1",
    )

    assert result["status"] == "refuted"


def test_supported_without_evidence_is_refused(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = _hypothesis(kernel)

    with pytest.raises(ValidationError, match="needs at least one evidence"):
        update_hypothesis(
            kernel, hypothesis, status="supported", statistics=_statistics(), session_id="s1"
        )

    stored = store.get(hypothesis)
    assert stored is not None and stored.payload["status"] == "open"


def test_unknown_evidence_is_refused(kernel: SqliteKernel) -> None:
    hypothesis = _hypothesis(kernel)

    with pytest.raises(ValidationError, match="does not exist"):
        update_hypothesis(
            kernel,
            hypothesis,
            status="refuted",
            evidence_ids=["nope"],
            statistics=_statistics(),
            session_id="s1",
        )


def test_a_paper_is_not_evidence_for_a_hypothesis(kernel: SqliteKernel) -> None:
    hypothesis = _hypothesis(kernel)
    paper = attach_entity(
        kernel,
        "paper",
        {"title": "A paper", "authors": ["A"], "year": 2024, "abstract": ""},
        session_id="s1",
    )

    with pytest.raises(ValidationError, match="only"):
        update_hypothesis(
            kernel,
            hypothesis,
            status="supported",
            evidence_ids=[paper],
            statistics=_statistics(),
            session_id="s1",
        )


def test_a_run_of_the_session_is_evidence(kernel: SqliteKernel, runs: SqliteRunRegistry) -> None:
    hypothesis = _hypothesis(kernel)
    runs.register("run-1", "s1")

    result = update_hypothesis(
        kernel,
        hypothesis,
        status="supported",
        evidence_ids=["run-1"],
        statistics=_statistics(),
        runs=runs,
        session_id="s1",
    )

    assert result["evidence"] == [{"id": "run-1", "kind": "run"}]
    # A run is not a corpus entity: it is recorded as a link id, not a corpus row.
    assert "run-1" in result["links"]


def test_the_change_leaves_an_audit_trail(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = _hypothesis(kernel)
    note = _note(kernel)

    update_hypothesis(
        kernel,
        hypothesis,
        status="refuted",
        evidence_ids=[note],
        statistics=_statistics(),
        session_id="s1",
    )

    with kernel.locked() as conn:
        rows = conn.execute(
            "SELECT action, detail FROM audit WHERE action = 'corpus.hypothesis'"
        ).fetchall()
    assert rows and "-> refuted" in rows[-1]["detail"]
    assert kernel.get_fact("s1", "corpus_hypothesis")["status"] == "refuted"


def test_the_evidence_link_is_recorded(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = _hypothesis(kernel)
    note = _note(kernel)

    update_hypothesis(
        kernel,
        hypothesis,
        status="supported",
        evidence_ids=[note],
        statistics=_statistics(),
        session_id="s1",
    )

    with kernel.locked() as conn:
        rows = conn.execute(
            "SELECT src_id, dst_id, rel FROM corpus_links WHERE rel = ?",
            (REL_HYPOTHESIS_EVIDENCE,),
        ).fetchall()
    assert [(row["src_id"], row["dst_id"]) for row in rows] == [(hypothesis, note)]


def test_the_inventory_lists_hypotheses_with_their_status(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = _hypothesis(kernel)
    _note(kernel)
    update_hypothesis(
        kernel,
        hypothesis,
        status="supported",
        evidence_ids=[_note(kernel)],
        statistics=_statistics(),
        session_id="s1",
    )

    entities = list_entities(kernel, session_id="s1", kind="hypothesis")

    assert [entity["id"] for entity in entities] == [hypothesis]
    assert entities[0]["payload"]["status"] == "supported"


def test_the_tool_answers_a_refused_change_as_a_result(kernel: SqliteKernel) -> None:
    hypothesis = _hypothesis(kernel)
    tools = CorpusTools(store=kernel, session_id="s1")

    result = tools.update_hypothesis(
        {
            "hypothesis_id": hypothesis,
            "status": "supported",
            "evidence_ids": [],
            "statistics": _statistics(),
        }
    )

    assert result.ok is False
    assert result.error_code == "invalid_hypothesis_update"


def test_the_list_tool_returns_the_corpus(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    _hypothesis(kernel)
    _note(kernel)
    tools = CorpusTools(store=kernel, session_id="s1")

    result = tools.list_corpus({"kind": "hypothesis"})

    assert result.ok is True
    assert result.data["entities"][0]["kind"] == "hypothesis"


# --- blocked: the hypothesis needs a human, not a verdict --------------------


def test_a_blocked_hypothesis_needs_a_reason_not_statistics(kernel: SqliteKernel) -> None:
    """A blocker is a question for a human, not a conclusion about the world."""
    store = SqliteCorpusStore(kernel)
    hypothesis = _hypothesis(kernel)

    result = update_hypothesis(
        kernel,
        hypothesis,
        status="blocked",
        blocked_reason="нужен доступ к закрытой базе",
        session_id="s1",
    )

    assert result["status"] == "blocked"
    stored = store.get(hypothesis)
    assert stored is not None
    assert stored.payload["status"] == "blocked"
    assert stored.payload["blocked_reason"] == "нужен доступ к закрытой базе"
    assert stored.payload.get("statistics") is None  # no verdict, no numbers


def test_blocked_without_a_reason_is_refused(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = _hypothesis(kernel)

    with pytest.raises(ValidationError, match="blocked_reason"):
        update_hypothesis(kernel, hypothesis, status="blocked", session_id="s1")

    stored = store.get(hypothesis)
    assert stored is not None and stored.payload["status"] == "open"


def test_reopening_a_blocked_hypothesis_clears_the_reason(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = _hypothesis(kernel)
    update_hypothesis(
        kernel, hypothesis, status="blocked", blocked_reason="нужен человек", session_id="s1"
    )

    update_hypothesis(kernel, hypothesis, status="open", session_id="s1")

    stored = store.get(hypothesis)
    assert stored is not None
    assert stored.payload["status"] == "open"
    assert stored.payload["blocked_reason"] is None


def test_the_tool_schema_and_handler_accept_blocked(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = _hypothesis(kernel)
    registry = ToolRegistry()
    CorpusTools(store=kernel, session_id="s1").register(registry)

    spec = next(entry for entry in registry.specs() if entry["name"] == "corpus_update_hypothesis")
    status_enum = spec["parameters"]["properties"]["status"]["enum"]
    assert "blocked" in status_enum
    assert "blocked_reason" in spec["parameters"]["properties"]

    result = ToolDispatcher().run(
        registry.get("corpus_update_hypothesis"),
        {
            "hypothesis_id": hypothesis,
            "status": "blocked",
            "blocked_reason": "нужен доступ к базе",
        },
    )

    assert result.ok is True
    assert result.data["status"] == "blocked"
    stored = store.get(hypothesis)
    assert stored is not None
    assert stored.payload["blocked_reason"] == "нужен доступ к базе"


def test_supported_still_requires_evidence_and_statistics(kernel: SqliteKernel) -> None:
    """The blocked path must not relax the closing gate."""
    tools = CorpusTools(store=kernel, session_id="s1")
    hypothesis = _hypothesis(kernel)

    without_stats = tools.update_hypothesis(
        {"hypothesis_id": hypothesis, "status": "supported", "evidence_ids": [_note(kernel)]}
    )
    without_evidence = tools.update_hypothesis(
        {
            "hypothesis_id": hypothesis,
            "status": "supported",
            "evidence_ids": [],
            "statistics": _statistics(),
        }
    )

    assert without_stats.ok is False and without_evidence.ok is False
    stored = SqliteCorpusStore(kernel).get(hypothesis)
    assert stored is not None and stored.payload["status"] == "open"

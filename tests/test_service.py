"""Provenance-checked corpus attachments (spec §8.1, §8.4).

A claim about the world is never stored without its paper and locator, an
algorithm always names the artifact it came from, and an experiment note's
numbers always point at the run or artifact that produced them. Entity, link,
audit entry and session fact land in one transaction.
"""

from __future__ import annotations

import pytest

from atlas.kernel import SqliteKernel
from atlas.models import Algorithm, Claim, ExperimentNote, ValidationError
from atlas.service import attach_algorithm, attach_claim, attach_experiment_note
from atlas.store import SqliteCorpusStore


def _paper_id(store: SqliteCorpusStore) -> str:
    return store.add_entity(
        "paper",
        {
            "title": "Single-cell RNA-seq of maize roots",
            "authors": ["Li, Q."],
            "year": 2024,
            "abstract": "We profile root cells across a drought time course.",
            "pmid": "12345678",
            "doi": "10.1000/xyz",
            "source": "pubmed",
        },
        session_id="s1",
    )


def _claim(paper_id: str) -> Claim:
    return Claim(
        text="Maize roots induce suberin biosynthesis under drought",
        paper_id=paper_id,
        locator="section:Results#p3",
        quote="suberin biosynthesis genes were induced 4-fold",
    )


def test_attach_claim_requires_source_and_locator(
    kernel: SqliteKernel, store: SqliteCorpusStore
) -> None:
    paper_id = _paper_id(store)

    with pytest.raises(ValidationError):
        attach_claim(
            kernel,
            Claim(text="unsourced", paper_id="", locator="section:Methods#p1", quote="q"),
            session_id="s1",
        )
    with pytest.raises(ValidationError):
        attach_claim(
            kernel,
            Claim(text="unlocated", paper_id=paper_id, locator="", quote="q"),
            session_id="s1",
        )

    assert [entity.id for entity in store.by_session("s1")] == [paper_id]
    assert kernel.get_fact("s1", "corpus_attach") is None


def test_attach_claim_commits_entity_link_audit_fact_atomically(
    kernel: SqliteKernel, store: SqliteCorpusStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper_id = _paper_id(store)

    entity_id = attach_claim(
        kernel,
        _claim(paper_id),
        session_id="s1",
        topic_id="t1",
        step_id="step-2",
        audit="claim from PMID 12345678",
    )

    entity = store.get(entity_id)
    assert entity is not None
    assert entity.kind == "claim"
    assert entity.topic_id == "t1"
    assert entity.session_id == "s1"
    assert entity.payload["locator"] == "section:Results#p3"

    with kernel.locked() as conn:
        links = conn.execute("SELECT src_id, dst_id, rel FROM corpus_links").fetchall()
        audits = conn.execute(
            "SELECT actor, action, session_id, detail FROM audit WHERE action = 'corpus.attach'"
        ).fetchall()
    assert [(row["src_id"], row["dst_id"], row["rel"]) for row in links] == [
        (entity_id, paper_id, "claim_of")
    ]
    assert [tuple(row) for row in audits] == [
        ("agent", "corpus.attach", "s1", "claim from PMID 12345678")
    ]

    fact = kernel.get_fact("s1", "corpus_attach")
    assert fact is not None
    assert fact["entity_id"] == entity_id
    assert fact["kind"] == "claim"
    assert fact["topic_id"] == "t1"
    assert fact["step_id"] == "step-2"

    # A failure after the entity and link were written rolls back all four rows.
    def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("audit journal is down")

    monkeypatch.setattr(kernel, "add_audit", _boom)
    with pytest.raises(RuntimeError):
        attach_claim(kernel, _claim(paper_id), session_id="s1", step_id="step-3")

    assert [item.id for item in store.by_session("s1")] == [paper_id, entity_id]
    with kernel.locked() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM corpus_links").fetchone()["n"] == 1
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM audit WHERE action = 'corpus.attach'"
            ).fetchone()["n"]
            == 1
        )
        # Facts are append-only: the failed attachment left no second revision.
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM session_facts"
                " WHERE session_id = ? AND kind = ?",
                ("s1", "corpus_attach"),
            ).fetchone()["n"]
            == 1
        )


def test_attach_algorithm_requires_artifact_sha256(
    kernel: SqliteKernel, store: SqliteCorpusStore
) -> None:
    unsourced = Algorithm(
        name="drought_eda",
        description="Differential expression over the drought time course",
        session_id="s1",
        artifact_path="runs/s1/drought_eda.py",
        sha256="",
    )
    with pytest.raises(ValidationError):
        attach_algorithm(kernel, unsourced, session_id="s1")

    entity_id = attach_algorithm(
        kernel,
        Algorithm(
            name="drought_eda",
            description="Differential expression over the drought time course",
            session_id="s1",
            artifact_path="runs/s1/drought_eda.py",
            sha256="a" * 64,
        ),
        session_id="s1",
    )

    entity = store.get(entity_id)
    assert entity is not None
    assert entity.kind == "algorithm"
    assert entity.payload["sha256"] == "a" * 64
    fact = kernel.get_fact("s1", "corpus_attach")
    assert fact is not None
    assert fact["entity_id"] == entity_id
    assert fact["kind"] == "algorithm"


def test_experiment_note_numbers_require_run_or_artifact(
    kernel: SqliteKernel, store: SqliteCorpusStore
) -> None:
    with pytest.raises(ValidationError):
        attach_experiment_note(
            kernel,
            ExperimentNote(text="library yield was 450 ng"),
            session_id="s1",
        )

    entity_id = attach_experiment_note(
        kernel,
        ExperimentNote(text="library yield was 450 ng", run_id="run-1"),
        session_id="s1",
    )
    entity = store.get(entity_id)
    assert entity is not None
    assert entity.kind == "experiment_note"
    assert entity.payload["run_id"] == "run-1"

    # Numbers may also be backed by the artifact they were read from, with no run.
    artifact_id = attach_experiment_note(
        kernel,
        ExperimentNote(text="library yield was 450 ng", artifact_path="runs/s1/qc.tsv"),
        session_id="s1",
    )
    artifact_note = store.get(artifact_id)
    assert artifact_note is not None
    assert artifact_note.payload["artifact_path"] == "runs/s1/qc.tsv"
    assert artifact_note.payload["run_id"] is None

    # A qualitative observation without numbers needs no run to back it.
    note_id = attach_experiment_note(
        kernel,
        ExperimentNote(text="the nuclei isolation protocol worked as written"),
        session_id="s1",
    )
    assert store.get(note_id) is not None

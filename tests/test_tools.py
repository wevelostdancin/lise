"""Agent-facing tools over the atlas corpus (T4).

The tools are the seam the model actually calls: the corpus attachment rules,
the bibliography export and the promotion proposal must hold at that seam, not
only in the service below it. Every tool result is structured and no handler
raises, so the failures below are asserted as results too.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

import atlas.tools.corpus as corpus_tool
from atlas.kernel import AtlasStore
from atlas.promote import PromotionRegistry
from atlas.store import SqliteCorpusStore
from atlas.tools.base import INVALID_ARGUMENTS, ToolDispatcher, ToolEffect, ToolRegistry
from atlas.tools.cite import ArtifactSink, CiteTools, render_bibtex
from atlas.tools.corpus import CorpusTools
from atlas.tools.promote import PROMOTION_REFUSED, UNKNOWN_ALGORITHM, PromoteTools

SESSION = "s-tools"
STATISTICS: dict[str, Any] = {
    "test": "Welch t-test",
    "n": 12,
    "effect_size": "log2FC=1.4",
    "padj": 0.01,
    "confounders_checked": ["batch", "sex"],
    "negative_control": "shuffled labels",
}


def _corpus_tools(kernel: AtlasStore, **kwargs: Any) -> tuple[CorpusTools, ToolRegistry]:
    registry = ToolRegistry()
    tools = CorpusTools(store=kernel, session_id=SESSION, **kwargs)
    tools.register(registry)
    return tools, registry


def _add(registry: ToolRegistry, kind: str, **args: Any) -> str:
    """Attach one entity through the real dispatcher; return its id."""
    result = ToolDispatcher().run(registry.get("corpus_add"), {"kind": kind, **args})
    assert result.ok, result.error
    return str(result.data["entity_id"])


# --- corpus_add: every kind, and every provenance refusal --------------------


def test_corpus_add_attaches_every_kind(kernel: AtlasStore, store: SqliteCorpusStore) -> None:
    _, registry = _corpus_tools(kernel)
    paper_id = _add(
        registry,
        "paper",
        payload={
            "title": "Drought response in maize roots",
            "authors": ["Li, Q.", "Doe, A."],
            "year": 2024,
            "abstract": "We profile maize roots across a drought time course.",
            "pmid": "123456",
            "doi": "10.1000/xyz",
            "source": "pubmed",
        },
    )
    payloads: dict[str, dict[str, Any]] = {
        "claim": {
            "text": "Roots change under drought",
            "paper_id": paper_id,
            "locator": "Fig 2",
            "quote": "Root mass increased under drought",
        },
        "dataset": {"description": "Expression series", "accession": "GSE1", "source": "geo"},
        "method": {
            "description": "RNA-seq differential expression",
            "paper_id": paper_id,
            "locator": "Methods",
        },
        "algorithm": {
            "name": "normalize",
            "description": "Normalize counts",
            "artifact_path": "artifacts/normalize.py",
            "sha256": "a" * 64,
        },
        "hypothesis": {"text": "Drought changes root mass", "status": "open"},
        "experiment_note": {"text": "Measured a 2-fold change", "run_id": "run-1"},
    }
    for kind, payload in payloads.items():
        entity_id = _add(registry, kind, payload=payload)
        entity = store.get(entity_id)
        assert entity is not None and entity.kind == kind, kind
        assert entity.session_id == SESSION, kind


def test_corpus_add_accepts_flat_aliases_and_keeps_the_session(
    kernel: AtlasStore, store: SqliteCorpusStore
) -> None:
    _, registry = _corpus_tools(kernel)
    claim_id = _add(
        registry,
        "claim",
        text="A claim",
        paper_id="paper-1",
        locator="p. 3",
        quote="the quoted sentence",
    )
    claim = store.get(claim_id)
    assert claim is not None and claim.payload["locator"] == "p. 3"

    algorithm_id = _add(
        registry,
        "algorithm",
        name="fit",
        description="Fit the model",
        artifact_path="artifacts/fit.py",
        sha256="b" * 64,
        payload={"session_id": "someone-else"},
    )
    algorithm = store.get(algorithm_id)
    # A payload never overrides the tool's session: it owns the provenance.
    assert algorithm is not None and algorithm.session_id == SESSION
    assert algorithm.payload["session_id"] == SESSION


@pytest.mark.parametrize(
    ("kind", "args"),
    [
        ("claim", {"text": "No locator", "paper_id": "paper-1", "quote": "q"}),
        (
            "algorithm",
            {"name": "fit", "description": "No digest", "artifact_path": "artifacts/fit.py"},
        ),
        ("experiment_note", {"text": "Measured 5 samples"}),
    ],
)
def test_corpus_add_refuses_a_provenance_break(
    kernel: AtlasStore, kind: str, args: dict[str, Any]
) -> None:
    _, registry = _corpus_tools(kernel)
    result = ToolDispatcher().run(registry.get("corpus_add"), {"kind": kind, **args})
    assert result.ok is False
    assert result.error_code == "invalid_entity"
    assert result.error and result.error.startswith("corpus_add:")


def test_corpus_add_refuses_an_unknown_kind_in_the_handler(kernel: AtlasStore) -> None:
    """A direct handler call still refuses an unknown kind (never a crash)."""
    tools, _ = _corpus_tools(kernel)
    result = tools.add({"kind": "not_a_kind", "payload": {}})
    assert result.ok is False and result.error_code == "invalid_entity"


# --- corpus_list -------------------------------------------------------------


def test_corpus_list_filters_by_kind_and_topic(kernel: AtlasStore) -> None:
    tools, registry = _corpus_tools(kernel)
    paper_id = _add(
        registry,
        "paper",
        payload={
            "title": "A paper",
            "authors": ["Doe, A."],
            "year": 2024,
            "abstract": "Abstract",
        },
    )
    assert paper_id
    # The topic is read lazily from the callback; exercise that path too.
    topic_tools, topic_registry = _corpus_tools(kernel, topic_id=lambda: "t1")
    hypothesis_id = _add(
        topic_registry, "hypothesis", payload={"text": "An open hypothesis", "status": "open"}
    )
    listed = tools.list_corpus({"kind": "hypothesis"})
    assert listed.ok is True
    assert [entity["id"] for entity in listed.data["entities"]] == [hypothesis_id]

    by_topic = topic_tools.list_corpus({})
    assert by_topic.ok is True
    assert by_topic.data["topic_id"] == "t1"
    assert all(entity["topic_id"] == "t1" for entity in by_topic.data["entities"])


# --- corpus_update_hypothesis ------------------------------------------------


def test_update_hypothesis_records_validated_statistics(
    kernel: AtlasStore, store: SqliteCorpusStore
) -> None:
    _, registry = _corpus_tools(kernel)
    hypothesis_id = _add(
        registry, "hypothesis", payload={"text": "Drought changes roots", "status": "open"}
    )
    note_id = _add(registry, "experiment_note", text="Measured a 2-fold change", run_id="run-1")
    result = ToolDispatcher().run(
        registry.get("corpus_update_hypothesis"),
        {
            "hypothesis_id": hypothesis_id,
            "status": "supported",
            "evidence_ids": [note_id],
            "statistics": STATISTICS,
            "note": "the note decided it",
        },
    )
    assert result.ok is True, result.error
    assert "statistics recorded" in result.output
    assert result.data["statistics"]["padj"] == 0.01
    assert [item["id"] for item in result.data["evidence"]] == [note_id]

    stored = store.get(hypothesis_id)
    assert stored is not None
    assert stored.payload["status"] == "supported"
    assert stored.payload["statistics"]["padj"] == 0.01
    assert stored.payload["links"] == [note_id]


def test_update_hypothesis_refuses_a_close_without_statistics(kernel: AtlasStore) -> None:
    _, registry = _corpus_tools(kernel)
    hypothesis_id = _add(
        registry, "hypothesis", payload={"text": "Drought changes roots", "status": "open"}
    )
    note_id = _add(registry, "experiment_note", text="Measured a 2-fold change", run_id="run-1")

    result = ToolDispatcher().run(
        registry.get("corpus_update_hypothesis"),
        {"hypothesis_id": hypothesis_id, "status": "refuted", "evidence_ids": [note_id]},
    )
    assert result.ok is False
    assert result.error_code == "invalid_hypothesis_update"
    assert "needs statistics" in (result.error or "")

    malformed = ToolDispatcher().run(
        registry.get("corpus_update_hypothesis"),
        {"hypothesis_id": hypothesis_id, "status": "supported", "statistics": "not an object"},
    )
    assert malformed.ok is False and malformed.error_code == INVALID_ARGUMENTS


def test_update_hypothesis_forwards_runs_from_the_constructor(
    kernel: AtlasStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tool owns the registry; the service must see it on every update."""

    @dataclass(frozen=True)
    class StubRuns:
        def find(self, *, run_id: str) -> None:
            return None

    seen: dict[str, Any] = {}

    def fake_update(store: AtlasStore, hypothesis_id: str, **kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return {"status": kwargs["status"], "evidence": [], "links": []}

    monkeypatch.setattr(corpus_tool, "update_hypothesis_status", fake_update)
    runs = StubRuns()
    tools, _ = _corpus_tools(kernel, runs=runs)

    result = tools.update_hypothesis({"hypothesis_id": "h1", "status": "open"})
    assert result.ok is True
    assert seen["runs"] is runs
    assert seen["session_id"] == SESSION


# --- bibtex_export -----------------------------------------------------------


class RecordingSink:
    """An ArtifactSink that records what it was asked to store."""

    def __init__(self) -> None:
        self.writes: list[tuple[str, str, bytes]] = []

    def put_bytes(self, session_id: str, name: str, data: bytes) -> str:
        self.writes.append((session_id, name, data))
        return f"artifacts/{session_id}/{name}"


def test_sink_satisfies_the_protocol() -> None:
    assert isinstance(RecordingSink(), ArtifactSink)


def test_render_bibtex_balances_braces_and_unique_keys() -> None:
    text = render_bibtex(
        [
            {
                "title": "A {braced} title\nwith a newline",
                "authors": ["Li, Q.", "Doe, A."],
                "year": 2024,
                "pmid": "42",
                "doi": "10.1/a",
            },
            {"title": "Second", "authors": ["Roe, B."], "year": 2025, "pmid": "42"},
            {"title": "Third", "authors": [], "year": 2020},
        ]
    )
    assert "@article{pmid42," in text
    assert "@article{pmid42_2," in text
    assert "@article{paper3," in text
    assert "title = {A (braced) title with a newline}" in text
    assert "author = {Li, Q. and Doe, A.}" in text
    assert "doi = {10.1/a}" in text
    assert text.endswith("\n")


def test_bibtex_export_renders_and_writes_to_the_sink(
    kernel: AtlasStore, store: SqliteCorpusStore
) -> None:
    _, corpus_registry = _corpus_tools(kernel)
    _add(
        corpus_registry,
        "paper",
        payload={
            "title": "Drought response in maize roots",
            "authors": ["Li, Q.", "Doe, A."],
            "year": 2024,
            "abstract": "Abstract",
            "pmid": "123456",
            "doi": "10.1000/xyz",
        },
    )
    sink = RecordingSink()
    registry = ToolRegistry()
    CiteTools(corpus=store, artifacts=sink, session_id=SESSION).register(registry)

    result = ToolDispatcher().run(registry.get("bibtex_export"), {})
    assert result.ok is True, result.error
    assert "@article{pmid123456," in result.output
    assert "title = {Drought response in maize roots}" in result.output
    assert "author = {Li, Q. and Doe, A.}" in result.output
    assert result.data["artifact"] == f"artifacts/{SESSION}/citations.bib"
    assert sink.writes == [(SESSION, "citations.bib", result.output.encode("utf-8"))]


def test_bibtex_export_needs_a_scope_and_reports_empty_corpora(
    store: SqliteCorpusStore,
) -> None:
    registry = ToolRegistry()
    CiteTools(corpus=store, session_id=SESSION).register(registry)
    # Without a tool session either, there is no export scope at all.
    no_scope_registry = ToolRegistry()
    CiteTools(corpus=store, session_id="").register(no_scope_registry)
    no_scope = ToolDispatcher().run(no_scope_registry.get("bibtex_export"), {})
    assert no_scope.ok is False and "topic_id" in (no_scope.error or "")

    empty = ToolDispatcher().run(registry.get("bibtex_export"), {"session_id": "s-empty"})
    assert empty.ok is False and "no papers" in (empty.error or "")


# --- promote -----------------------------------------------------------------


class SkillTarget:
    """A minimal deployment target plugin; validates its own file format."""

    name = "skill"

    def target_path(self, slug: str, root: Path) -> Path:
        return root / slug / "SKILL.md"

    def validate(self, content: str) -> None:
        if not content.startswith("---"):
            raise ValueError("a SKILL.md needs frontmatter")


SKILL_CONTENT = "---\nname: demo\ndescription: a demo skill\n---\n# Demo\n"


def _promote_registry(kernel: AtlasStore, root: Path) -> ToolRegistry:
    targets = PromotionRegistry()
    targets.register(SkillTarget())
    registry = ToolRegistry()
    PromoteTools(store=kernel, session_id=SESSION, registry=targets, root=root).register(registry)
    return registry


def _algorithm_id(registry: ToolRegistry, *, sha256: str = "c" * 64) -> str:
    return _add(
        registry,
        "algorithm",
        name="demo",
        description="A promotion candidate",
        artifact_path="artifacts/demo.py",
        sha256=sha256,
    )


def test_promote_tool_creates_a_pending_proposal(kernel: AtlasStore, tmp_path: Path) -> None:
    corpus_registry = ToolRegistry()
    CorpusTools(store=kernel, session_id=SESSION).register(corpus_registry)
    algorithm_id = _algorithm_id(corpus_registry)
    root = tmp_path / "skills"
    registry = _promote_registry(kernel, root)

    result = ToolDispatcher().run(
        registry.get("promote"),
        {
            "algorithm_id": algorithm_id,
            "target": "skill",
            "name": "demo-skill",
            "content": SKILL_CONTENT,
        },
    )
    assert result.ok is True, result.error
    assert result.data["approval_required"] is True
    proposal = result.data["proposal"]
    assert proposal["status"] == "pending"
    assert proposal["target"] == "skill"
    assert proposal["name"] == "demo-skill"
    assert proposal["payload"]["content"] == SKILL_CONTENT
    assert (
        proposal["payload"]["content_sha256"]
        == hashlib.sha256(SKILL_CONTENT.encode("utf-8")).hexdigest()
    )
    assert proposal["target_path"] == str((root / "demo-skill" / "SKILL.md").resolve())
    # The proposal writes nothing outside the database until a human approves.
    assert not (root / "demo-skill").exists()


def test_promote_tool_reports_unknown_algorithm_and_target(
    kernel: AtlasStore, tmp_path: Path
) -> None:
    corpus_registry = ToolRegistry()
    CorpusTools(store=kernel, session_id=SESSION).register(corpus_registry)
    algorithm_id = _algorithm_id(corpus_registry)
    registry = _promote_registry(kernel, tmp_path / "skills")

    unknown = ToolDispatcher().run(
        registry.get("promote"),
        {
            "algorithm_id": "missing",
            "target": "skill",
            "name": "demo-skill",
            "content": SKILL_CONTENT,
        },
    )
    assert unknown.ok is False and unknown.error_code == UNKNOWN_ALGORITHM

    # "pipeline" is a valid argument but no plugin is registered for it.
    unknown_target = ToolDispatcher().run(
        registry.get("promote"),
        {
            "algorithm_id": algorithm_id,
            "target": "pipeline",
            "name": "demo-skill",
            "content": "name: demo",
        },
    )
    assert unknown_target.ok is False and unknown_target.error_code == PROMOTION_REFUSED


def test_all_tools_register_with_read_effect(kernel: AtlasStore, store: SqliteCorpusStore) -> None:
    registry = ToolRegistry()
    CorpusTools(store=kernel, session_id=SESSION).register(registry)
    CiteTools(corpus=store, session_id=SESSION).register(registry)
    targets = PromotionRegistry()
    targets.register(SkillTarget())
    PromoteTools(store=kernel, session_id=SESSION, registry=targets, root=Path("skills")).register(
        registry
    )
    assert set(registry.effects()) == {
        "corpus_add",
        "corpus_list",
        "corpus_update_hypothesis",
        "bibtex_export",
        "promote",
    }
    assert set(registry.effects().values()) == {ToolEffect.READ}

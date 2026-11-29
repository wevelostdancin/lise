"""Adversarial coverage for the five L1 production gaps (schema v2).

The tests in this file are written from the requirements, not from the happy
paths of the implementation. Each section attacks one gap: artifact binding,
identity/dedupe, SQL isolation, pagination, and lineage/migration.
"""

from __future__ import annotations

import ast
import inspect
import json
import sqlite3
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import pytest

import lise.service as service
import lise.topics as topics
from lise.artifacts import (
    ArtifactRef,
    InMemoryArtifactStore,
    check_quote,
    normalize_text,
    sha256_of,
)
from lise.kernel import (
    SCHEMA_VERSION,
    V1_STATEMENTS,
    DuplicateKeyError,
    SchemaError,
    SqliteKernel,
)
from lise.models import (
    MAX_PAYLOAD_BYTES,
    Claim,
    Lineage,
    Method,
    Paper,
    ValidationError,
    canonical_identifiers,
    canonical_payload,
    citation_token,
    identity_key,
    normalize_identifier,
    payload_size,
)
from lise.service import (
    REL_CLAIM_PAPER,
    add_evidence,
    attach_claim,
    attach_method,
    attach_paper,
    citecheck,
    create_hypothesis,
    evidence_of,
    hypothesis_history,
    list_entities,
    update_hypothesis,
)
from lise.topics import create_topic, list_topics, set_session_topic, topic_corpus

ARTICLE = "Alpha beta gamma delta epsilon. The treated cohort improved slightly."
QUOTE = "beta gamma"
SPAN = (ARTICLE.index(QUOTE), ARTICLE.index(QUOTE) + len(QUOTE))


class _LyingArtifactStore:
    """A store that serves different bytes under a digest it did not hash."""

    def __init__(self, sha256: str, served: str) -> None:
        self.sha256 = sha256
        self.served = served

    def put(self, text: str) -> ArtifactRef:
        digest = sha256_of(normalize_text(text))
        return ArtifactRef(digest, f"memory:{digest}", len(text), len(text.encode()))

    def get(self, sha256: str) -> str:
        if sha256 != self.sha256:
            raise LookupError(sha256)
        return self.served

    def has(self, sha256: str) -> bool:
        return sha256 == self.sha256


class _ProtocolOnlyStore:
    """Kernel facade that exposes only documented store methods.

    There is deliberately no locked()/connection here: the domain layer must
    work through store methods alone.
    """

    _ALLOWED = frozenset(
        {
            "write_transaction",
            "add_audit",
            "audit_by_action",
            "set_fact",
            "get_fact",
            "corpus",
            "put_artifact",
            "get_artifact",
            "add_run",
            "get_run",
        }
    )

    def __init__(self, kernel: SqliteKernel) -> None:
        object.__setattr__(self, "_kernel", kernel)

    def __getattr__(self, name: str) -> Any:
        if name not in self._ALLOWED:
            raise AttributeError(f"domain code must not use {name}")
        return getattr(self._kernel, name)


def _paper(identifier: str, **overrides: object) -> Paper:
    fields: dict[str, object] = {
        "title": f"Paper {identifier}",
        "authors": ("Doe J",),
        "year": 2024,
        "doi": f"10.1000/{identifier}",
    }
    fields.update(overrides)
    return Paper(**fields)  # type: ignore[arg-type]


def _claim(paper_id: str, **overrides: object) -> Claim:
    fields: dict[str, object] = {
        "text": "A finding from the article",
        "paper_id": paper_id,
        "locator": "p.1",
        "quote": QUOTE,
        "quote_offsets": SPAN,
    }
    fields.update(overrides)
    return Claim(**fields)  # type: ignore[arg-type]


def _with_article(
    kernel: SqliteKernel, identifier: str, *, session: str = "s1"
) -> tuple[str, InMemoryArtifactStore]:
    artifacts = InMemoryArtifactStore()
    paper_id = attach_paper(
        kernel,
        _paper(identifier),
        session_id=session,
        artifact_text=ARTICLE,
        artifact_store=artifacts,
    )
    return paper_id, artifacts


def _hypothesis_with_claim(
    kernel: SqliteKernel, paper_id: str, artifacts: InMemoryArtifactStore
) -> tuple[str, str]:
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", artifact_store=artifacts)
    hypothesis_id = create_hypothesis(kernel, "H?", session_id="s1")
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    return hypothesis_id, claim_id


# -- 1. Artifact binding --------------------------------------------------


def test_same_length_hallucinated_quote_is_refused(kernel: SqliteKernel) -> None:
    paper_id, artifacts = _with_article(kernel, "art-1")
    swapped = "gamma beta"  # exactly len(QUOTE), but not the text at SPAN
    assert len(swapped) == len(QUOTE)
    claim = _claim(paper_id, quote=swapped)
    with pytest.raises(ValidationError, match="does not match"):
        attach_claim(kernel, claim, session_id="s1", artifact_store=artifacts)
    assert kernel.corpus().count(kind="claim") == 0


def test_offset_just_past_the_artifact_end_is_refused(kernel: SqliteKernel) -> None:
    paper_id, artifacts = _with_article(kernel, "art-2")
    start = len(ARTICLE) - len(QUOTE) + 1
    claim = _claim(paper_id, quote_offsets=(start, start + len(QUOTE)))
    with pytest.raises(ValidationError, match="outside the artifact"):
        attach_claim(kernel, claim, session_id="s1", artifact_store=artifacts)


def test_empty_artifact_cannot_carry_a_nonempty_quote(kernel: SqliteKernel) -> None:
    artifacts = InMemoryArtifactStore()
    paper_id = attach_paper(
        kernel,
        _paper("art-3"),
        session_id="s1",
        artifact_text="",
        artifact_store=artifacts,
    )
    recorded = kernel.get_artifact(sha256_of(""))
    assert recorded is not None and recorded["chars"] == 0
    claim = _claim(paper_id, quote="x", quote_offsets=(0, 1))
    with pytest.raises(ValidationError, match="outside the artifact"):
        attach_claim(kernel, claim, session_id="s1", artifact_store=artifacts)


def test_declared_artifact_without_a_store_is_not_silently_skipped(kernel: SqliteKernel) -> None:
    artifacts = InMemoryArtifactStore()
    paper_id = attach_paper(
        kernel,
        _paper("art-4"),
        session_id="s1",
        artifact_text=ARTICLE,
        artifact_store=artifacts,
    )
    with pytest.raises(ValidationError, match="pass artifact_store"):
        attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)


def test_artifact_text_without_a_store_is_refused(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError, match="needs an artifact store"):
        attach_paper(kernel, _paper("art-5"), session_id="s1", artifact_text=ARTICLE)


def test_citecheck_without_a_store_reports_unverified_artifact(kernel: SqliteKernel) -> None:
    paper_id, artifacts = _with_article(kernel, "art-6")
    hypothesis_id, _ = _hypothesis_with_claim(kernel, paper_id, artifacts)
    unchecked = citecheck(kernel, hypothesis_id, require_artifact=False)
    assert unchecked.ok is False
    assert any("was not checked" in problem for problem in unchecked.problems)
    checked = citecheck(kernel, hypothesis_id, artifact_store=artifacts)
    assert checked.ok is True


def test_citecheck_sees_quote_span_corrupted_in_artifact_store(kernel: SqliteKernel) -> None:
    paper_id, artifacts = _with_article(kernel, "art-7")
    hypothesis_id, _ = _hypothesis_with_claim(kernel, paper_id, artifacts)
    sha = sha256_of(ARTICLE)
    corrupted = list(ARTICLE)
    corrupted[SPAN[0]] = "Z"  # inside the quoted span, same length
    artifacts._texts[sha] = "".join(corrupted)
    report = citecheck(kernel, hypothesis_id, artifact_store=artifacts)
    assert report.ok is False
    assert any("quote does not match artifact" in p for p in report.problems)


def test_attach_claim_rejects_text_that_does_not_hash_to_the_declared_sha(
    kernel: SqliteKernel,
) -> None:
    genuine = "The result was positive in cohort A."
    served = "The result was negative in cohort A."
    sha = sha256_of(genuine)
    assert sha != sha256_of(served)
    paper_id = attach_paper(
        kernel,
        _paper("art-8", artifact_sha256=sha, artifact_uri=f"memory:{sha}"),
        session_id="s1",
    )
    quote = "negative in cohort"
    offsets = (served.index(quote), served.index(quote) + len(quote))
    lying = _LyingArtifactStore(sha, served)
    with pytest.raises(ValidationError, match=r"sha256|artifact"):
        attach_claim(
            kernel,
            _claim(paper_id, quote=quote, quote_offsets=offsets),
            session_id="s1",
            artifact_store=lying,
        )


def test_citecheck_rejects_text_that_does_not_hash_to_the_declared_sha(
    kernel: SqliteKernel,
) -> None:
    genuine = "The treated cohort improved; control stayed flat."
    served = "The treated cohort improved; control stayed FLAT."
    assert sha256_of(genuine) != sha256_of(served)
    sha = sha256_of(genuine)
    paper_id = attach_paper(
        kernel,
        _paper("art-9", artifact_sha256=sha, artifact_uri=f"memory:{sha}"),
        session_id="s1",
    )
    real = InMemoryArtifactStore()
    real._texts[sha] = genuine
    quote = "treated cohort improved"
    offsets = (genuine.index(quote), genuine.index(quote) + len(quote))
    claim_id = attach_claim(
        kernel,
        _claim(paper_id, quote=quote, quote_offsets=offsets),
        session_id="s1",
        artifact_store=real,
    )
    hypothesis_id = create_hypothesis(kernel, "H?", session_id="s1")
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    lying = _LyingArtifactStore(sha, served)
    report = citecheck(kernel, hypothesis_id, artifact_store=lying)
    assert report.ok is False
    assert any("sha256" in problem.lower() for problem in report.problems)


def test_check_quote_is_a_pure_span_check() -> None:
    assert check_quote("abcdef", (1, 4), "bcd") is None
    assert check_quote("abcdef", (4, 7), "efgh") is not None
    assert check_quote("abcdef", (0, 3), "abc ") is not None


# -- 2. Identity and deduplication ----------------------------------------


def test_doi_spelling_and_case_converge_on_one_paper(kernel: SqliteKernel) -> None:
    first = attach_paper(
        kernel,
        _paper("doi-1", doi="https://doi.org/10.1000/UPPER", pmid=None),
        session_id="s1",
    )
    second = attach_paper(
        kernel,
        _paper("doi-1", doi="  doi:10.1000/upper  ", pmid=None),
        session_id="s2",
    )
    third = attach_paper(
        kernel,
        _paper("doi-1", doi="http://dx.doi.org/10.1000/upper", pmid=None),
        session_id="s3",
    )
    assert first == second == third
    assert kernel.corpus().count(kind="paper") == 1
    assert kernel.corpus().identifiers_of(first) == {"doi": "10.1000/upper"}


def test_pmid_and_doi_in_different_sessions_resolve_to_one_node(kernel: SqliteKernel) -> None:
    first = attach_paper(
        kernel, _paper("joint", pmid=" 12345 ", doi="https://doi.org/10.1/ABC"), session_id="a"
    )
    second = attach_paper(kernel, _paper("joint", pmid="12345", doi="doi:10.1/abc"), session_id="b")
    assert first == second
    entity = kernel.corpus().get(first)
    assert entity is not None and entity.session_id == "a"
    assert kernel.corpus().count(kind="paper") == 1
    assert kernel.corpus().find_by_dedupe_key("paper:pmid:12345") is not None


def test_claim_dedupe_by_token_survives_forged_tokens_and_new_locators(
    kernel: SqliteKernel,
) -> None:
    paper_id = attach_paper(kernel, _paper("claim-dedupe"), session_id="s1")
    attacker = _claim(paper_id, citation_token="forged-one", locator="p.1")
    again = replace(attacker, citation_token="forged-two", locator="p.99")
    first = attach_claim(kernel, attacker, session_id="s1", require_artifact=False)
    second = attach_claim(kernel, again, session_id="s2", require_artifact=False)
    assert first == second
    stored = kernel.corpus().get(first)
    assert stored is not None
    assert stored.payload["citation_token"] == citation_token(paper_id, SPAN, QUOTE)
    assert stored.payload["locator"] == "p.1"
    links = [link for link in kernel.corpus().links_of(first) if link.rel == REL_CLAIM_PAPER]
    assert len(links) == 1
    assert kernel.corpus().count(kind="claim") == 1


def test_empty_identifier_sets_are_safe_at_the_store_boundary(kernel: SqliteKernel) -> None:
    corpus = kernel.corpus()
    assert canonical_identifiers({}) == {}
    assert identity_key("paper", {}) is None
    assert corpus.resolve_paper({}) is None
    corpus.index_identifiers("no-such-paper", {})
    assert corpus.identifiers_of("no-such-paper") == {}


def test_paper_with_only_blank_identifiers_is_refused(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError, match="identifier"):
        attach_paper(
            kernel,
            _paper("blank", pmid="  ", doi="", pmcid=None, openalex_id=" "),
            session_id="s1",
        )
    assert kernel.corpus().count(kind="paper") == 0


def test_dedupe_key_is_unique_at_the_store_level(kernel: SqliteKernel) -> None:
    payload = canonical_payload("paper", asdict(_paper("unique")))
    corpus = kernel.corpus()
    with kernel.write_transaction():
        first = corpus.add_entity("paper", payload, dedupe_key="paper:doi:10.1000/unique")
    with pytest.raises(DuplicateKeyError), kernel.write_transaction():
        corpus.add_entity("paper", payload, dedupe_key="paper:doi:10.1000/unique")
    assert corpus.count(kind="paper") == 1
    assert corpus.find_by_dedupe_key("paper:doi:10.1000/unique") is not None
    assert corpus.get(first) is not None


def test_identifier_normalization_edges() -> None:
    assert normalize_identifier("doi", "HTTPS://DOI.ORG/10.1/ABC ") == "10.1/abc"
    assert normalize_identifier("doi", "") is None
    assert normalize_identifier("pmcid", " pmc123 ") == "PMC123"
    assert normalize_identifier("pmcid", "PMC123") == "PMC123"
    assert normalize_identifier("openalex_id", "https://openalex.org/W42") == "W42"
    assert normalize_identifier("openalex_id", "openalex:w42") == "W42"
    assert normalize_identifier("pmid", " 007 ") == "007"


# -- 3. SQL isolation -----------------------------------------------------


def _sql_execution_calls(module: Any) -> list[str]:
    tree = ast.parse(inspect.getsource(module))
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr in {"execute", "executemany", "executescript", "commit", "rollback"}:
            found.append(node.func.attr)
        if (
            node.func.attr == "connect"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "sqlite3"
        ):
            found.append("sqlite3.connect")
    return found


def test_domain_modules_contain_no_sql_execution_calls() -> None:
    assert _sql_execution_calls(service) == []
    assert _sql_execution_calls(topics) == []


def test_domain_operations_run_against_a_protocol_only_store(kernel: SqliteKernel) -> None:
    facade = _ProtocolOnlyStore(kernel)
    paper_id = attach_paper(facade, _paper("proxy"), session_id="s1")
    artifacts = InMemoryArtifactStore()
    claim_id = attach_claim(
        facade,
        _claim(paper_id, quote=QUOTE, quote_offsets=SPAN),
        session_id="s1",
        artifact_store=artifacts,
        # This test exercises the store protocol, not provenance: the paper here
        # has no text, so the claim is admitted in the inherited-corpus read mode.
        require_artifact=False,
    )
    hypothesis_id = create_hypothesis(facade, "H?", session_id="s1")
    add_evidence(
        facade,
        hypothesis_id,
        claim_id,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    update_hypothesis(facade, hypothesis_id, status="supported", session_id="s1")
    attach_method(facade, Method("m", paper_id, "p.2"), session_id="s1")
    assert [row["version"] for row in hypothesis_history(facade, hypothesis_id)] == [1, 2]
    assert len(evidence_of(facade, hypothesis_id)) == 1
    assert citecheck(facade, hypothesis_id, require_artifact=False).ok is True
    assert len(list_entities(facade, kind="paper")) == 1
    topic = create_topic(facade, "Proxy topic")
    set_session_topic(facade, "s1", topic.id)
    assert topics.get_topic(facade, topic.id) is not None
    assert len(list_topics(facade)) == 1
    assert len(topic_corpus(kernel.corpus(), facade, topic.id)) >= 2


def test_service_writes_use_one_managed_transaction(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "H?", session_id="s1")
    statements: list[str] = []
    with kernel.locked() as conn:
        conn.set_trace_callback(statements.append)
        try:
            update_hypothesis(
                kernel, hypothesis_id, status="blocked", blocked_reason="no data", session_id="s1"
            )
        finally:
            conn.set_trace_callback(None)
    upper = [statement.upper() for statement in statements]
    assert sum("BEGIN IMMEDIATE" in statement for statement in upper) == 1
    assert sum(statement.startswith("COMMIT") for statement in upper) == 1
    assert not any("CREATE " in statement or "ALTER " in statement for statement in upper)


def test_topic_reads_do_not_touch_transactions(kernel: SqliteKernel) -> None:
    create_topic(kernel, "T1")
    statements: list[str] = []
    with kernel.locked() as conn:
        conn.set_trace_callback(statements.append)
        try:
            rows = list_topics(kernel)
        finally:
            conn.set_trace_callback(None)
    assert len(rows) == 1
    upper = [statement.upper() for statement in statements]
    assert not any("BEGIN" in statement for statement in upper)
    assert not any("INSERT" in statement for statement in upper)


# -- 4. Pagination and query count ----------------------------------------


def test_pagination_edges_return_empty_pages(kernel: SqliteKernel) -> None:
    for index in range(5):
        attach_paper(kernel, _paper(f"page-{index}"), session_id="s1")
    assert list_entities(kernel, kind="paper", limit=0) == []
    assert list_entities(kernel, kind="paper", limit=-3) == []
    assert list_entities(kernel, kind="paper", limit=2, offset=100) == []
    assert [
        item["payload"]["doi"] for item in list_entities(kernel, kind="paper", limit=2, offset=4)
    ] == ["10.1000/page-0"]


def test_equal_created_at_still_yields_a_stable_total_order(kernel: SqliteKernel) -> None:
    payloads = [
        canonical_payload("paper", asdict(_paper(f"tie-{index}", pmid=f"tie-{index}", doi=None)))
        for index in range(4)
    ]
    with kernel.write_transaction() as conn:
        for index, payload in enumerate(payloads):
            conn.execute(
                "INSERT INTO corpus_entities"
                " (id, kind, topic_id, session_id, created_at, payload)"
                " VALUES (?, 'paper', NULL, 's1', '2026-01-01T00:00:00+00:00', ?)",
                (f"tie-id-{index}", json.dumps(payload, sort_keys=True)),
            )
    first = list_entities(kernel, kind="paper", limit=2, offset=0)
    again = list_entities(kernel, kind="paper", limit=2, offset=0)
    second = list_entities(kernel, kind="paper", limit=2, offset=2)
    assert [item["id"] for item in first] == [item["id"] for item in again]
    assert {item["id"] for item in first}.isdisjoint(item["id"] for item in second)
    assert {item["id"] for item in first + second} == {f"tie-id-{i}" for i in range(4)}


def test_page_sql_carries_limit_and_offset(kernel: SqliteKernel) -> None:
    for index in range(30):
        attach_paper(kernel, _paper(f"sql-page-{index}"), session_id="s1")
    statements: list[str] = []
    with kernel.locked() as conn:
        conn.set_trace_callback(statements.append)
        try:
            page = list_entities(kernel, kind="paper", limit=7, offset=21)
            total = kernel.corpus().count(kind="paper")
        finally:
            conn.set_trace_callback(None)
    assert len(page) == 7
    assert total == 30
    sql = " ".join(statements).upper()
    assert "LIMIT" in sql and "OFFSET" in sql and "COUNT(*)" in sql


def test_list_topics_with_fifty_threads_issues_one_select(kernel: SqliteKernel) -> None:
    created = [create_topic(kernel, f"Topic {index}") for index in range(50)]
    for index, topic in enumerate(created[:5]):
        set_session_topic(kernel, f"session-{index}", topic.id)
        attach_paper(kernel, _paper(f"topic-paper-{index}"), session_id=f"session-{index}")
    statements: list[str] = []
    with kernel.locked() as conn:
        conn.set_trace_callback(statements.append)
        try:
            rows = list_topics(kernel)
        finally:
            conn.set_trace_callback(None)
    selects = [
        statement
        for statement in statements
        if statement.lstrip().upper().startswith(("SELECT", "WITH"))
    ]
    assert len(selects) == 1
    by_id = {row["id"]: row for row in rows}
    assert len(by_id) == 50
    assert sum(row["papers"] for row in rows) == 5
    assert all("papers" in row and "claims" in row and "hypotheses" in row for row in rows)


# -- 5. Lineage, runs and migration ---------------------------------------


def test_empty_lineage_fields_are_dropped() -> None:
    body = canonical_payload(
        "paper",
        {
            "title": "T",
            "authors": ["A"],
            "year": 2024,
            "doi": "10.1/x",
            "lineage": {"agent": "  ", "model": None, "tool": " pubmed ", "run_id": "r-1"},
        },
    )
    assert body["lineage"] == {"tool": "pubmed", "run_id": "r-1"}
    assert payload_size(body) <= MAX_PAYLOAD_BYTES


@pytest.mark.parametrize("bad_lineage", [{"temperature": "0.2"}, {"agent": 7}, ["agent"]])
def test_invalid_lineage_shapes_are_refused(bad_lineage: object) -> None:
    with pytest.raises(ValidationError):
        canonical_payload(
            "paper",
            {"title": "T", "authors": ["A"], "year": 2024, "doi": "10.1/x", "lineage": bad_lineage},
        )


def test_lineage_budget_is_enforced_but_a_large_valid_record_fits() -> None:
    base = {"title": "T", "authors": ["A"], "year": 2024, "doi": "10.1/x"}
    with pytest.raises(ValidationError, match="budget"):
        canonical_payload("paper", {**base, "lineage": {"agent": "x" * 5000}})
    body = canonical_payload("paper", {**base, "lineage": {"agent": "x" * 3000}})
    assert payload_size(body) <= MAX_PAYLOAD_BYTES


def test_lineage_reaches_every_entity_kind(kernel: SqliteKernel) -> None:
    lineage = Lineage(agent="scout", model="m-1", prompt_version="p2", tool="api")
    paper_id = attach_paper(
        kernel, _paper("lin-1"), session_id="s1", lineage=lineage, run_id="run-lin"
    )
    claim_id = attach_claim(
        kernel,
        _claim(paper_id),
        session_id="s1",
        lineage=lineage,
        run_id="run-lin",
        require_artifact=False,
    )
    method_id = attach_method(
        kernel, Method("m", paper_id, "p.2"), session_id="s1", lineage=lineage, run_id="run-lin"
    )
    hypothesis_id = create_hypothesis(
        kernel, "H?", session_id="s1", lineage=lineage, run_id="run-lin"
    )
    for entity_id in (paper_id, claim_id, method_id, hypothesis_id):
        entity = kernel.corpus().get(entity_id)
        assert entity is not None
        assert entity.payload["lineage"] == {
            "agent": "scout",
            "model": "m-1",
            "prompt_version": "p2",
            "tool": "api",
            "run_id": "run-lin",
        }
        assert payload_size(entity.payload) <= MAX_PAYLOAD_BYTES


def test_run_id_reaches_all_audited_writes_and_versions(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper("run-audit"), session_id="s1", run_id="run-A")
    claim_id = attach_claim(
        kernel, _claim(paper_id), session_id="s1", run_id="run-B", require_artifact=False
    )
    hypothesis_id = create_hypothesis(kernel, "H?", session_id="s1", run_id="run-C")
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        session_id="s1",
        run_id="run-D",
        justification="the claim supports the hypothesis",
    )
    update_hypothesis(kernel, hypothesis_id, status="open", session_id="s1", run_id="run-E")
    with kernel.locked() as conn:
        rows = conn.execute(
            "SELECT action, run_id FROM audit WHERE run_id IS NOT NULL ORDER BY id"
        ).fetchall()
    assert [(row["action"], row["run_id"]) for row in rows] == [
        ("attach_paper", "run-A"),
        ("attach_claim", "run-B"),
        ("create_hypothesis", "run-C"),
        ("add_evidence", "run-D"),
        ("update_hypothesis", "run-E"),
    ]
    assert [row["run_id"] for row in hypothesis_history(kernel, hypothesis_id)] == [
        "run-C",
        "run-E",
    ]


def _v1_database(
    path: Path,
    entities: list[tuple[str, str, dict[str, object]]],
    *,
    audits: list[tuple[str, str, str]] | None = None,
    versions: list[tuple[str, int, str]] | None = None,
) -> None:
    conn = sqlite3.connect(path)
    for statement in V1_STATEMENTS:
        conn.execute(statement)
    conn.execute("INSERT INTO schema_meta (id, version) VALUES (1, 1)")
    for entity_id, kind, payload in entities:
        conn.execute(
            "INSERT INTO corpus_entities"
            " (id, kind, topic_id, session_id, created_at, payload)"
            " VALUES (?, ?, NULL, 's1', '2026-01-01T00:00:00+00:00', ?)",
            (entity_id, kind, json.dumps(payload, sort_keys=True)),
        )
    for actor, action, detail in audits or []:
        conn.execute(
            "INSERT INTO audit (actor, action, session_id, detail, created_at)"
            " VALUES (?, ?, 's1', ?, '2026-01-01T00:00:00+00:00')",
            (actor, action, detail),
        )
    for hypothesis_id, version, status in versions or []:
        conn.execute(
            "INSERT INTO corpus_hypothesis_versions"
            " (hypothesis_id, version, status, note, evidence_count, actor, created_at)"
            " VALUES (?, ?, ?, NULL, 0, 'agent', '2026-01-01T00:00:00+00:00')",
            (hypothesis_id, version, status),
        )
    conn.commit()
    conn.close()


def test_v1_migration_keeps_rows_audits_and_versions(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    paper_payload = {
        "title": "Legacy",
        "authors": ["A"],
        "year": 2020,
        "pmid": " 1 ",
        "doi": "https://doi.org/10.1/LEGACY",
    }
    legacy_claim = {
        "text": "Legacy claim",
        "paper_id": "p1",
        "locator": "p.1",
        "quote": "q",
        "quote_offsets": [0, 1],
        "citation_token": "c00000000001",
    }
    _v1_database(
        path,
        [
            ("p1", "paper", paper_payload),
            ("c1", "claim", legacy_claim),
            ("h1", "hypothesis", {"text": "H", "status": "open", "version": 1}),
        ],
        audits=[("agent", "attach_paper", "paper p1")],
        versions=[("h1", 1, "open")],
    )
    with SqliteKernel(path) as kernel:
        assert kernel.schema_version == SCHEMA_VERSION
        corpus = kernel.corpus()
        assert corpus.get("p1") is not None
        assert corpus.get("c1") is not None
        assert corpus.get("h1") is not None
        assert corpus.identifiers_of("p1") == {"pmid": "1", "doi": "10.1/legacy"}
        assert corpus.find_by_dedupe_key("paper:pmid:1") is not None
        assert corpus.find_by_dedupe_key(identity_key("claim", legacy_claim)) is not None
        with kernel.locked() as conn:
            audit_rows = conn.execute("SELECT actor, action, detail, run_id FROM audit").fetchall()
            version_rows = conn.execute(
                "SELECT version, status, run_id FROM corpus_hypothesis_versions"
            ).fetchall()
        assert [
            (row["actor"], row["action"], row["detail"], row["run_id"]) for row in audit_rows
        ] == [("agent", "attach_paper", "paper p1", None)]
        assert [(row["version"], row["status"], row["run_id"]) for row in version_rows] == [
            (1, "open", None)
        ]
    with SqliteKernel(path) as reopened:
        assert reopened.schema_version == SCHEMA_VERSION
        assert reopened.corpus().count() == 3


def test_v1_migration_survives_duplicate_keys_without_losing_rows(tmp_path: Path) -> None:
    path = tmp_path / "dupes.db"
    payload = {"title": "Same", "authors": ["A"], "year": 2020, "pmid": "7", "doi": "10.1/dupe"}
    claim_payload = {
        "text": "C",
        "paper_id": "p1",
        "locator": "p.1",
        "quote": "q",
        "quote_offsets": [0, 1],
        "citation_token": "cdupe0000001",
    }
    _v1_database(
        path,
        [
            ("p1", "paper", payload),
            ("p2", "paper", payload),
            ("c1", "claim", claim_payload),
            ("c2", "claim", claim_payload),
        ],
    )
    with SqliteKernel(path) as kernel:
        corpus = kernel.corpus()
        assert corpus.count() == 4
        with kernel.locked() as conn:
            unkeyed = conn.execute(
                "SELECT COUNT(*) AS n FROM corpus_entities WHERE dedupe_key IS NULL"
            ).fetchone()
            identifiers = conn.execute("SELECT COUNT(*) AS n FROM paper_identifiers").fetchone()
        assert unkeyed is not None and unkeyed["n"] == 2
        assert identifiers is not None and identifiers["n"] == 2
        assert corpus.resolve_paper({"pmid": "7"}) in {"p1", "p2"}
        assert corpus.find_by_dedupe_key(identity_key("claim", claim_payload)) is not None


def test_future_schema_version_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "future.db"
    conn = sqlite3.connect(path)
    for statement in V1_STATEMENTS:
        conn.execute(statement)
    conn.execute("INSERT INTO schema_meta (id, version) VALUES (1, ?)", (SCHEMA_VERSION + 1,))
    conn.commit()
    conn.close()
    with pytest.raises(SchemaError, match="newer"):
        SqliteKernel(path)

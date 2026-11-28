"""Tests for lineage, run manifests, pagination and the schema v2 migration."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from lise.kernel import (
    SCHEMA_VERSION,
    V1_STATEMENTS,
    V2_STATEMENTS,
    V3_STATEMENTS,
    SqliteKernel,
)
from lise.models import (
    Claim,
    Lineage,
    Paper,
    ValidationError,
    canonical_payload,
    citation_token,
    identity_key,
)
from lise.service import (
    add_evidence,
    attach_claim,
    attach_paper,
    citecheck,
    create_hypothesis,
    evidence_of,
    hypothesis_history,
    list_entities,
    update_hypothesis,
)
from lise.topics import create_topic, list_topics, set_session_topic


def _paper(pmid: str, **overrides: object) -> Paper:
    fields: dict[str, object] = {
        "title": f"Paper {pmid}",
        "authors": ("Doe J",),
        "year": 2026,
        "pmid": pmid,
    }
    fields.update(overrides)
    return Paper(**fields)  # type: ignore[arg-type]


# -- lineage --------------------------------------------------------------


def test_lineage_is_stored_on_the_entity(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(
        kernel,
        _paper("1"),
        session_id="s1",
        lineage=Lineage(agent="scout", model="m-1", prompt_version="p7", tool="pubmed"),
        run_id="run-1",
    )
    entity = kernel.corpus().get(paper_id)
    assert entity is not None
    assert entity.payload["lineage"] == {
        "agent": "scout",
        "model": "m-1",
        "prompt_version": "p7",
        "tool": "pubmed",
        "run_id": "run-1",
    }


def test_empty_lineage_costs_no_bytes() -> None:
    body = canonical_payload(
        "paper",
        {"title": "T", "authors": ["A"], "year": 2024, "doi": "10.1/x", "lineage": {}},
    )
    assert body["lineage"] is None


def test_unknown_lineage_field_is_refused() -> None:
    with pytest.raises(ValidationError, match="unknown lineage field"):
        canonical_payload(
            "paper",
            {
                "title": "T",
                "authors": ["A"],
                "year": 2024,
                "doi": "10.1/x",
                "lineage": {"temperature": "0.2"},
            },
        )


def test_lineage_values_must_be_strings() -> None:
    with pytest.raises(ValidationError, match="must be strings"):
        canonical_payload(
            "paper",
            {
                "title": "T",
                "authors": ["A"],
                "year": 2024,
                "doi": "10.1/x",
                "lineage": {"agent": 7},
            },
        )


# -- run manifests --------------------------------------------------------


def test_run_manifest_round_trip(kernel: SqliteKernel) -> None:
    kernel.add_run(
        "run-1",
        model="m-1",
        prompt_version="p7",
        knowledge_cutoff="2022-01-01",
        seed="42",
        spend_usd=1.25,
        payload={"topic": "t1"},
    )
    run = kernel.get_run("run-1")
    assert run is not None
    assert run["model"] == "m-1"
    assert run["knowledge_cutoff"] == "2022-01-01"
    assert run["seed"] == "42"
    assert run["spend_usd"] == pytest.approx(1.25)
    assert run["payload"] == {"topic": "t1"}
    assert kernel.get_run("missing") is None


def test_run_manifest_is_written_once(kernel: SqliteKernel) -> None:
    kernel.add_run("run-1", model="first")
    kernel.add_run("run-1", model="second")
    run = kernel.get_run("run-1")
    assert run is not None
    assert run["model"] == "first"


def test_run_id_reaches_the_audit_journal(kernel: SqliteKernel) -> None:
    attach_paper(kernel, _paper("1"), session_id="s1", run_id="run-9")
    with kernel.locked() as conn:
        row = conn.execute(
            "SELECT run_id FROM audit WHERE action = 'attach_paper' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    assert row["run_id"] == "run-9"


def test_run_id_reaches_hypothesis_versions(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "H", session_id="s1", run_id="run-1")
    update_hypothesis(kernel, hypothesis_id, status="open", session_id="s1", run_id="run-2")
    assert [row["run_id"] for row in hypothesis_history(kernel, hypothesis_id)] == [
        "run-1",
        "run-2",
    ]


# -- pagination -----------------------------------------------------------


def test_list_entities_pages_newest_first(kernel: SqliteKernel) -> None:
    for index in range(5):
        attach_paper(kernel, _paper(str(index)), session_id="s1")
    page = list_entities(kernel, kind="paper", limit=2)
    assert [row["payload"]["pmid"] for row in page] == ["4", "3"]
    next_page = list_entities(kernel, kind="paper", limit=2, offset=2)
    assert [row["payload"]["pmid"] for row in next_page] == ["2", "1"]


def test_list_entities_asks_the_database_for_one_page(kernel: SqliteKernel) -> None:
    for index in range(20):
        attach_paper(kernel, _paper(str(index)), session_id="s1")
    statements: list[str] = []
    with kernel.locked() as conn:
        conn.set_trace_callback(statements.append)
        list_entities(kernel, kind="paper", limit=3, offset=4)
        conn.set_trace_callback(None)
    sql = " ".join(statements).upper()
    assert "LIMIT" in sql
    assert "OFFSET" in sql


def test_before_id_walks_backwards_without_offset(kernel: SqliteKernel) -> None:
    for index in range(5):
        attach_paper(kernel, _paper(str(index)), session_id="s1")
    first = list_entities(kernel, kind="paper", limit=2)
    assert [row["payload"]["pmid"] for row in first] == ["4", "3"]
    second = list_entities(kernel, kind="paper", limit=2, before_id=first[-1]["id"])
    assert [row["payload"]["pmid"] for row in second] == ["2", "1"]
    third = list_entities(kernel, kind="paper", limit=2, before_id=second[-1]["id"])
    assert [row["payload"]["pmid"] for row in third] == ["0"]
    assert list_entities(kernel, kind="paper", limit=2, before_id=third[-1]["id"]) == []


def test_before_id_page_carries_no_offset(kernel: SqliteKernel) -> None:
    for index in range(20):
        attach_paper(kernel, _paper(str(index)), session_id="s1")
    cursor = list_entities(kernel, kind="paper", limit=3)[-1]["id"]
    statements: list[str] = []
    with kernel.locked() as conn:
        conn.set_trace_callback(statements.append)
        page = list_entities(kernel, kind="paper", limit=3, before_id=cursor)
        conn.set_trace_callback(None)
    assert len(page) == 3
    sql = " ".join(statements).upper()
    assert "ROWID <" in sql
    assert "OFFSET" not in sql


def test_before_id_keeps_the_kind_filter(kernel: SqliteKernel) -> None:
    first_paper = attach_paper(kernel, _paper("1"), session_id="s1")
    quote = "the first quote"
    attach_claim(
        kernel,
        Claim(
            text=quote,
            paper_id=first_paper,
            locator="p.1",
            quote=quote,
            quote_offsets=(0, len(quote)),
        ),
        session_id="s1",
        require_artifact=False,
    )
    second_paper = attach_paper(kernel, _paper("2"), session_id="s1")
    newer_quote = "the second quote"
    newer_claim = attach_claim(
        kernel,
        Claim(
            text=newer_quote,
            paper_id=second_paper,
            locator="p.1",
            quote=newer_quote,
            quote_offsets=(0, len(newer_quote)),
        ),
        session_id="s1",
        require_artifact=False,
    )
    older = list_entities(kernel, kind="claim", limit=1, before_id=newer_claim)
    assert [row["kind"] for row in older] == ["claim"]
    assert older[0]["payload"]["quote"] == "the first quote"


def test_before_id_pages_inside_a_topic(kernel: SqliteKernel) -> None:
    topic = create_topic(kernel, "Topic")
    ids = [
        attach_paper(kernel, _paper(f"topic-{index}"), session_id="s1", topic_id=topic.id)
        for index in range(4)
    ]
    first = list_entities(kernel, topic_id=topic.id, limit=2)
    assert [row["id"] for row in first] == [ids[3], ids[2]]
    second = list_entities(kernel, topic_id=topic.id, limit=2, before_id=first[-1]["id"])
    assert [row["id"] for row in second] == [ids[1], ids[0]]


def test_unknown_before_id_is_refused(kernel: SqliteKernel) -> None:
    attach_paper(kernel, _paper("known"), session_id="s1")
    with pytest.raises(ValueError, match="before_id"):
        list_entities(kernel, kind="paper", limit=2, before_id="missing-id")


def test_offset_and_before_id_are_mutually_exclusive(kernel: SqliteKernel) -> None:
    attach_paper(kernel, _paper("both"), session_id="s1")
    cursor = list_entities(kernel, kind="paper", limit=1)[0]["id"]
    with pytest.raises(ValueError, match="before_id"):
        list_entities(kernel, kind="paper", limit=1, offset=1, before_id=cursor)


def test_list_topics_issues_one_query(kernel: SqliteKernel) -> None:
    for index in range(5):
        create_topic(kernel, f"Topic {index}")
    statements: list[str] = []
    with kernel.locked() as conn:
        conn.set_trace_callback(statements.append)
        topics = list_topics(kernel)
        conn.set_trace_callback(None)
    assert len(topics) == 5
    queries = [sql for sql in statements if sql.strip().upper().startswith(("SELECT", "WITH"))]
    assert len(queries) == 1


def test_evidence_reads_are_batched(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper("1"), session_id="s1")
    hypothesis_id = create_hypothesis(kernel, "H", session_id="s1")
    for index in range(20):
        quote = f"quote number {index}"
        claim_id = attach_claim(
            kernel,
            Claim(
                text=quote,
                paper_id=paper_id,
                locator=f"p.{index}",
                quote=quote,
                quote_offsets=(0, len(quote)),
            ),
            session_id="s1",
            require_artifact=False,
        )
        add_evidence(
            kernel,
            hypothesis_id,
            claim_id,
            session_id="s1",
            justification="the claim supports the hypothesis",
        )

    statements: list[str] = []
    with kernel.locked() as conn:
        conn.set_trace_callback(statements.append)
        rows = evidence_of(kernel, hypothesis_id)
        conn.set_trace_callback(None)
    assert len(rows) == 20
    selects = [sql for sql in statements if sql.strip().upper().startswith("SELECT")]
    assert len(selects) <= 3


def test_topic_counts_still_include_session_entities(kernel: SqliteKernel) -> None:
    topic = create_topic(kernel, "Topic")
    set_session_topic(kernel, "s1", topic.id)
    attach_paper(kernel, _paper("1"), session_id="s1")
    attach_paper(kernel, _paper("2"), session_id="s1", topic_id=topic.id)
    rows = {row["id"]: row for row in list_topics(kernel)}
    assert rows[topic.id]["papers"] == 2


# -- schema migration -----------------------------------------------------


def _v1_database(
    path: Path,
    rows: list[tuple[str, str, dict[str, object]]],
    links: list[tuple[str, str, str]] | None = None,
) -> None:
    """Build a schema v1 database the way lise 0.2 left it."""
    conn = sqlite3.connect(path)
    for statement in V1_STATEMENTS:
        conn.execute(statement)
    conn.execute("INSERT INTO schema_meta (id, version) VALUES (1, 1)")
    for entity_id, kind, payload in rows:
        conn.execute(
            "INSERT INTO corpus_entities"
            " (id, kind, topic_id, session_id, created_at, payload)"
            " VALUES (?, ?, NULL, 's1', '2026-01-01T00:00:00+00:00', ?)",
            (entity_id, kind, json.dumps(payload, sort_keys=True)),
        )
    for src_id, dst_id, rel in links or []:
        conn.execute(
            "INSERT INTO corpus_links"
            " (src_id, dst_id, rel, confidence, reviewer_id, created_at)"
            " VALUES (?, ?, ?, 1.0, 'agent', '2026-01-01T00:00:00+00:00')",
            (src_id, dst_id, rel),
        )
    conn.commit()
    conn.close()


def _v2_database(
    path: Path,
    rows: list[tuple[str, str, dict[str, object]]],
    links: list[tuple[str, str, str]] | None = None,
) -> None:
    """Build a schema v2 database the way lise 0.4 left it."""
    conn = sqlite3.connect(path)
    for statement in (*V1_STATEMENTS, *V2_STATEMENTS):
        if callable(statement):
            statement(conn)
        else:
            conn.execute(statement)
    conn.execute("INSERT INTO schema_meta (id, version) VALUES (1, 2)")
    for entity_id, kind, payload in rows:
        conn.execute(
            "INSERT INTO corpus_entities"
            " (id, kind, topic_id, session_id, created_at, payload)"
            " VALUES (?, ?, NULL, 's1', '2026-01-01T00:00:00+00:00', ?)",
            (entity_id, kind, json.dumps(payload, sort_keys=True)),
        )
    for src_id, dst_id, rel in links or []:
        conn.execute(
            "INSERT INTO corpus_links"
            " (src_id, dst_id, rel, confidence, reviewer_id, created_at)"
            " VALUES (?, ?, ?, 1.0, 'agent', '2026-01-01T00:00:00+00:00')",
            (src_id, dst_id, rel),
        )
    conn.commit()
    conn.close()


def _v3_database(
    path: Path,
    rows: list[tuple[str, str, dict[str, object]]],
    links: list[tuple[str, str, str]] | None = None,
) -> None:
    """Build a schema v3 database the way lise 0.4 left it."""
    conn = sqlite3.connect(path)
    for statement in (*V1_STATEMENTS, *V2_STATEMENTS, *V3_STATEMENTS):
        if callable(statement):
            statement(conn)
        else:
            conn.execute(statement)
    conn.execute("INSERT INTO schema_meta (id, version) VALUES (1, 3)")
    for entity_id, kind, payload in rows:
        conn.execute(
            "INSERT INTO corpus_entities"
            " (id, kind, topic_id, session_id, created_at, payload)"
            " VALUES (?, ?, NULL, 's1', '2026-01-01T00:00:00+00:00', ?)",
            (entity_id, kind, json.dumps(payload, sort_keys=True)),
        )
    for src_id, dst_id, rel in links or []:
        conn.execute(
            "INSERT INTO corpus_links"
            " (src_id, dst_id, rel, confidence, reviewer_id, created_at)"
            " VALUES (?, ?, ?, 1.0, 'agent', '2026-01-01T00:00:00+00:00')",
            (src_id, dst_id, rel),
        )
    conn.commit()
    conn.close()


def test_v3_database_upgrades_to_provenanced_edges(tmp_path: Path) -> None:
    path = tmp_path / "v3.db"
    _v3_database(
        path,
        [
            ("paper-1", "paper", {"title": "T", "authors": ["A"], "year": 2020, "pmid": "1"}),
            (
                "claim-1",
                "claim",
                {
                    "text": "C",
                    "paper_id": "paper-1",
                    "locator": "p.1",
                    "quote": "q",
                    "quote_offsets": [0, 1],
                },
            ),
        ],
        links=[("claim-1", "paper-1", "claim_of")],
    )
    with SqliteKernel(path) as kernel:
        assert kernel.schema_version == SCHEMA_VERSION
        corpus = kernel.corpus()
        (legacy,) = corpus.links_of("claim-1")
        assert (legacy.version, legacy.justification, legacy.source) == (1, None, None)
        with (
            pytest.raises(
                sqlite3.DatabaseError, match="requires non-empty justification and source"
            ),
            kernel.locked() as conn,
        ):
            conn.execute(
                "INSERT INTO corpus_links"
                " (src_id, dst_id, rel, version, confidence, reviewer_id, created_at)"
                " VALUES ('claim-1', 'paper-1', 'claim_of', 2, 1.0, 'agent', 'now')"
            )
        corpus.link("claim-1", "paper-1", "claim_of", justification="the quote", source="paper-1")
        latest = corpus.links_of("claim-1")[0]
        assert (latest.version, latest.justification, latest.source) == (2, "the quote", "paper-1")


def test_v2_database_upgrades_links_and_dates(tmp_path: Path) -> None:
    path = tmp_path / "v2.db"
    _v2_database(
        path,
        [
            (
                "paper-1",
                "paper",
                {
                    "title": "Dated",
                    "authors": ["A"],
                    "year": 2020,
                    "pmid": "1",
                    "published_at": "2019-03-04",
                },
            ),
            (
                "claim-1",
                "claim",
                {
                    "text": "Legacy claim",
                    "paper_id": "paper-1",
                    "locator": "p.1",
                    "quote": "q",
                    "quote_offsets": [0, 1],
                },
            ),
        ],
        links=[("claim-1", "paper-1", "claim_of")],
    )
    with SqliteKernel(path) as kernel:
        assert kernel.schema_version == SCHEMA_VERSION
        assert [
            (link.rel, link.version, link.run_id) for link in kernel.corpus().links_of("claim-1")
        ] == [("claim_of", 1, None)]
        with kernel.locked() as conn:
            row = conn.execute(
                "SELECT published_at FROM corpus_entities WHERE id = 'paper-1'"
            ).fetchone()
        assert row["published_at"] == "2019-03-04"


def test_v1_database_is_migrated_and_backfilled(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    _v1_database(
        path,
        [
            (
                "paper-1",
                "paper",
                {
                    "title": "Legacy",
                    "authors": ["A"],
                    "year": 2020,
                    "pmid": " 1 ",
                    "doi": "https://doi.org/10.1/LEGACY",
                },
            ),
            (
                "claim-1",
                "claim",
                {
                    "text": "Legacy claim",
                    "paper_id": "paper-1",
                    "locator": "p.1",
                    "quote": "q",
                    "quote_offsets": [0, 1],
                    "citation_token": "clegacy000001",
                },
            ),
        ],
    )
    with SqliteKernel(path) as kernel:
        assert kernel.schema_version == SCHEMA_VERSION
        corpus = kernel.corpus()
        assert corpus.identifiers_of("paper-1") == {"pmid": "1", "doi": "10.1/legacy"}
        assert corpus.find_by_dedupe_key("paper:pmid:1") is not None
        legacy_claim = {
            "text": "Legacy claim",
            "paper_id": "paper-1",
            "locator": "p.1",
            "quote": "q",
            "quote_offsets": [0, 1],
            "citation_token": "clegacy000001",
        }
        assert corpus.find_by_dedupe_key(identity_key("claim", legacy_claim)) is not None
        assert corpus.get("claim-1") is not None


def test_v1_links_migrate_as_version_one(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    _v1_database(
        path,
        [
            ("paper-1", "paper", {"title": "Legacy", "authors": ["A"], "year": 2020, "pmid": "1"}),
            (
                "claim-1",
                "claim",
                {
                    "text": "Legacy claim",
                    "paper_id": "paper-1",
                    "locator": "p.1",
                    "quote": "q",
                    "quote_offsets": [0, 1],
                },
            ),
        ],
        links=[("claim-1", "paper-1", "claim_of")],
    )
    with SqliteKernel(path) as kernel:
        corpus = kernel.corpus()
        assert kernel.schema_version == SCHEMA_VERSION
        current = corpus.links_of("claim-1", rel="claim_of")
        assert [(link.dst_id, link.version, link.run_id) for link in current] == [
            ("paper-1", 1, None)
        ]
        assert [
            link.version for link in corpus.link_versions("claim-1", "paper-1", "claim_of")
        ] == [1]


def test_v1_payload_dates_are_backfilled_into_the_column(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    _v1_database(
        path,
        [
            (
                "paper-1",
                "paper",
                {
                    "title": "Dated",
                    "authors": ["A"],
                    "year": 2020,
                    "pmid": "1",
                    "published_at": "2019-03-04",
                },
            ),
            (
                "paper-2",
                "paper",
                {
                    "title": "Empty date",
                    "authors": ["A"],
                    "year": 2020,
                    "pmid": "2",
                    "published_at": "",
                },
            ),
            ("paper-3", "paper", {"title": "No date", "authors": ["A"], "year": 2020, "pmid": "3"}),
            (
                "paper-4",
                "paper",
                {
                    "title": "Bad date",
                    "authors": ["A"],
                    "year": 2020,
                    "pmid": "4",
                    "published_at": "2020-99-99",
                },
            ),
        ],
    )
    with SqliteKernel(path) as kernel:
        with kernel.locked() as conn:
            rows = {
                row["id"]: row["published_at"]
                for row in conn.execute("SELECT id, published_at FROM corpus_entities")
            }
        assert rows == {
            "paper-1": "2019-03-04",
            "paper-2": None,
            "paper-3": None,
            "paper-4": None,
        }
        assert [
            paper.id for paper in kernel.corpus().page(kind="paper", published_before="2020-01-01")
        ] == ["paper-1"]


def test_citecheck_flags_a_legacy_edge_only_in_strict_mode(tmp_path: Path) -> None:
    path = tmp_path / "v3.db"
    _v3_database(
        path,
        [
            ("paper-1", "paper", {"title": "T", "authors": ["A"], "year": 2020, "pmid": "1"}),
            (
                "claim-1",
                "claim",
                {
                    "text": "C",
                    "paper_id": "paper-1",
                    "locator": "p.1",
                    "quote": "q",
                    "quote_offsets": [0, 1],
                    "citation_token": citation_token("paper-1", (0, 1), "q"),
                },
            ),
            ("hypothesis-1", "hypothesis", {"text": "H", "status": "open", "version": 1}),
        ],
        links=[("hypothesis-1", "claim-1", "supports")],
    )
    with SqliteKernel(path) as kernel:
        assert citecheck(kernel, "hypothesis-1", require_artifact=False).ok
        strict = citecheck(
            kernel, "hypothesis-1", require_edge_provenance=True, require_artifact=False
        )
        assert not strict.ok
        assert any("justification" in problem for problem in strict.problems)
        assert any("source" in problem for problem in strict.problems)


def test_v1_duplicates_do_not_break_the_migration(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    payload = {"title": "Same", "authors": ["A"], "year": 2020, "pmid": "7"}
    _v1_database(path, [("paper-1", "paper", payload), ("paper-2", "paper", payload)])
    with SqliteKernel(path) as kernel:
        assert kernel.schema_version == SCHEMA_VERSION
        with kernel.locked() as conn:
            unkeyed = conn.execute(
                "SELECT COUNT(*) AS n FROM corpus_entities WHERE dedupe_key IS NULL"
            ).fetchone()
        assert unkeyed is not None
        assert unkeyed["n"] == 1
        assert kernel.corpus().find_by_dedupe_key("paper:pmid:7") is not None


def test_topic_listing_includes_session_entities(kernel: SqliteKernel) -> None:
    topic = create_topic(kernel, "Bound")
    set_session_topic(kernel, "s1", topic.id)
    session_only = attach_paper(kernel, _paper("1"), session_id="s1")
    tagged = attach_paper(kernel, _paper("2"), session_id="s2", topic_id=topic.id)

    ids = {row["id"] for row in list_entities(kernel, topic_id=topic.id, kind="paper")}
    assert ids == {session_only, tagged}
    assert kernel.corpus().count(topic_id=topic.id, kind="paper") == 2
    rows = {row["id"]: row for row in list_topics(kernel)}
    assert rows[topic.id]["papers"] == 2


def test_run_spend_accumulates(kernel: SqliteKernel) -> None:
    kernel.add_run("run-1", model="m")
    assert kernel.record_run_spend("run-1", 1.5) == pytest.approx(1.5)
    assert kernel.record_run_spend("run-1", 0.5) == pytest.approx(2.0)
    run = kernel.get_run("run-1")
    assert run is not None
    assert run["spend_usd"] == pytest.approx(2.0)
    assert run["model"] == "m"
    with pytest.raises(KeyError, match="unknown run"):
        kernel.record_run_spend("missing", 1.0)


def test_run_spend_refuses_non_finite_amounts(kernel: SqliteKernel) -> None:
    kernel.add_run("run-1")
    for bad in (float("nan"), float("inf"), -1.0):
        with pytest.raises(ValueError, match="finite non-negative"):
            kernel.record_run_spend("run-1", bad)
    with pytest.raises(ValueError, match="finite non-negative"):
        kernel.add_run("run-2", spend_usd=float("nan"))
    run = kernel.get_run("run-1")
    assert run is not None
    assert run["spend_usd"] == pytest.approx(0.0)

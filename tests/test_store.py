"""Corpus store tests: validation, links and FTS-backed search."""

from __future__ import annotations

import base64
import json
import sqlite3
from typing import Any

import pytest

from lise.kernel import DuplicateKeyError, SqliteKernel
from lise.lexicon import synonyms
from lise.models import ValidationError, canonical_payload, identity_key
from lise.store import SqliteCorpusStore
from lise.store import _encode_cursor as _make_cursor
from lise.topics import create_topic


@pytest.fixture
def store(kernel: SqliteKernel) -> SqliteCorpusStore:
    """A corpus store on the shared kernel fixture."""
    return SqliteCorpusStore(kernel)


def paper(title: str, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "title": title,
        "authors": ["A. Author"],
        "year": 2024,
        "doi": "10.1000/x",
    }
    payload.update(overrides)
    return payload


def claim(text: str) -> dict[str, Any]:
    quote = "q"
    return {
        "text": text,
        "paper_id": "p1",
        "locator": "section:Results",
        "quote": quote,
        "quote_offsets": [0, len(quote)],
    }


def method(description: str) -> dict[str, Any]:
    return {"description": description, "paper_id": "p1", "locator": "section:Methods"}


def test_add_get_and_update_payload(store: SqliteCorpusStore) -> None:
    entity_id = store.add_entity("paper", paper("Original title"))
    entity = store.get(entity_id)
    assert entity is not None
    assert entity.kind == "paper"
    assert entity.payload["title"] == "Original title"

    store.update_payload(entity_id, paper("Revised title"))
    updated = store.get(entity_id)
    assert updated is not None
    assert updated.payload["title"] == "Revised title"
    assert updated.created_at == entity.created_at
    assert updated.topic_id is None
    assert updated.session_id is None


def test_invalid_payload_on_add_is_refused(store: SqliteCorpusStore) -> None:
    with pytest.raises(ValidationError, match="identifier"):
        store.add_entity(
            "paper",
            paper(
                "Untraceable",
                doi=None,
                pmid=None,
                pmcid=None,
                openalex_id=None,
            ),
        )
    assert store.search("Untraceable") == []


def test_update_payload_of_missing_entity_is_refused(store: SqliteCorpusStore) -> None:
    with pytest.raises(ValidationError, match="unknown corpus entity"):
        store.update_payload("missing", paper("Any title"))


def test_link_requires_justification_and_source(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis_id = store.add_entity("hypothesis", canonical_payload("hypothesis", {"text": "H"}))
    claim_id = store.add_entity("claim", canonical_payload("claim", claim("C")))
    with pytest.raises(ValidationError, match="justification"):
        store.link(hypothesis_id, claim_id, "supports", justification="  ", source="paper-1")
    with pytest.raises(ValidationError, match="source"):
        store.link(hypothesis_id, claim_id, "supports", justification="why", source="")


def test_a_new_justification_is_a_new_version(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis_id = store.add_entity("hypothesis", canonical_payload("hypothesis", {"text": "H"}))
    claim_id = store.add_entity("claim", canonical_payload("claim", claim("C")))
    store.link(hypothesis_id, claim_id, "supports", justification="first", source="paper-1")
    store.link(hypothesis_id, claim_id, "supports", justification="second", source="paper-1")

    store.link(hypothesis_id, claim_id, "supports", justification="second", source="paper-2")
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        justification="second",
        source="paper-2",
        resolve_method="name-index",
    )

    versions = store.link_versions(hypothesis_id, claim_id, "supports")
    assert [link.version for link in versions] == [1, 2, 3, 4]
    assert [link.justification for link in versions] == ["first", "second", "second", "second"]
    assert [link.source for link in versions] == ["paper-1", "paper-1", "paper-2", "paper-2"]
    assert [link.resolve_method for link in versions] == [None, None, None, "name-index"]


def test_link_refuses_a_confidence_outside_the_unit_interval(
    store: SqliteCorpusStore,
) -> None:
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    claim_id = store.add_entity("claim", claim("C"))
    with pytest.raises(ValidationError, match="confidence"):
        store.link(
            hypothesis_id,
            claim_id,
            "supports",
            confidence=float("nan"),
            justification="the claim supports the hypothesis",
            source="p1",
        )
    with pytest.raises(ValidationError, match="confidence"):
        store.link(
            hypothesis_id,
            claim_id,
            "supports",
            confidence=1.5,
            justification="the claim supports the hypothesis",
            source="p1",
        )


def test_link_to_missing_entity_raises_integrity_error(store: SqliteCorpusStore) -> None:
    entity_id = store.add_entity("paper", paper("Endpoint"))
    with pytest.raises(sqlite3.IntegrityError):
        store.link(
            entity_id,
            "missing",
            "supports",
            justification="the claim supports the hypothesis",
            source="p1",
        )


def test_repeated_link_updates_confidence(store: SqliteCorpusStore) -> None:
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    claim_id = store.add_entity("claim", claim("C"))
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        confidence=0.2,
        reviewer_id="agent",
        justification="the claim supports the hypothesis",
        source="p1",
    )
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        confidence=0.9,
        reviewer_id="human",
        justification="the claim supports the hypothesis",
        source="p1",
    )

    links = store.links_of(hypothesis_id)
    assert len(links) == 1
    assert links[0].dst_id == claim_id
    assert links[0].confidence == pytest.approx(0.9)
    assert links[0].reviewer_id == "human"


def test_link_appends_a_version_when_the_state_changes(store: SqliteCorpusStore) -> None:
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    claim_id = store.add_entity("claim", claim("C"))
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        confidence=0.2,
        reviewer_id="agent",
        justification="the claim supports the hypothesis",
        source="p1",
    )
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        confidence=0.9,
        reviewer_id="human",
        justification="the claim supports the hypothesis",
        source="p1",
    )

    versions = store.link_versions(hypothesis_id, claim_id, "supports")
    assert [link.version for link in versions] == [1, 2]
    assert [link.confidence for link in versions] == [0.2, 0.9]
    current = store.links_of(hypothesis_id, rel="supports")
    assert len(current) == 1
    assert current[0].confidence == pytest.approx(0.9)
    assert current[0].version == 2


def test_repeating_the_same_link_adds_no_version(store: SqliteCorpusStore) -> None:
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    claim_id = store.add_entity("claim", claim("C"))
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        confidence=0.5,
        reviewer_id="agent",
        justification="the claim supports the hypothesis",
        source="p1",
    )
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        confidence=0.5,
        reviewer_id="agent",
        justification="the claim supports the hypothesis",
        source="p1",
    )

    assert len(store.link_versions(hypothesis_id, claim_id, "supports")) == 1


def test_a_new_run_id_is_a_new_version(store: SqliteCorpusStore) -> None:
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    claim_id = store.add_entity("claim", claim("C"))
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        run_id="run-1",
        justification="the claim supports the hypothesis",
        source="p1",
    )
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        run_id="run-2",
        justification="the claim supports the hypothesis",
        source="p1",
    )

    assert [link.run_id for link in store.link_versions(hypothesis_id, claim_id, "supports")] == [
        "run-1",
        "run-2",
    ]


def test_links_are_append_only_in_the_database(
    store: SqliteCorpusStore, kernel: SqliteKernel
) -> None:
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    claim_id = store.add_entity("claim", claim("C"))
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        justification="the claim supports the hypothesis",
        source="p1",
    )
    with pytest.raises(sqlite3.DatabaseError, match="append-only"), kernel.locked() as conn:
        conn.execute("UPDATE corpus_links SET confidence = 0.1")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"), kernel.locked() as conn:
        conn.execute("DELETE FROM corpus_links")


def test_links_of_filters_by_rel(store: SqliteCorpusStore) -> None:
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    claim_id = store.add_entity("claim", claim("C"))
    paper_id = store.add_entity("paper", paper("P"))
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        justification="the claim supports the hypothesis",
        source="p1",
    )
    store.link(
        hypothesis_id,
        paper_id,
        "refutes",
        justification="the claim supports the hypothesis",
        source="p1",
    )

    assert len(store.links_of(hypothesis_id)) == 2
    supporting = store.links_of(hypothesis_id, rel="supports")
    assert [link.dst_id for link in supporting] == [claim_id]
    assert store.links_of(hypothesis_id, rel="neutral") == []


def _published_column(kernel: SqliteKernel, entity_id: str) -> str | None:
    with kernel.locked() as conn:
        row = conn.execute(
            "SELECT published_at FROM corpus_entities WHERE id = ?", (entity_id,)
        ).fetchone()
    return None if row is None else row["published_at"]


def test_published_at_follows_the_payload(store: SqliteCorpusStore, kernel: SqliteKernel) -> None:
    entity_id = store.add_entity("paper", paper("Dated", published_at="2020-05-01"))
    assert _published_column(kernel, entity_id) == "2020-05-01"

    store.update_payload(entity_id, paper("Dated", published_at="2021-01-02"))
    assert _published_column(kernel, entity_id) == "2021-01-02"


def test_published_at_treats_unknown_and_malformed_dates_as_absent(
    store: SqliteCorpusStore, kernel: SqliteKernel
) -> None:
    unknown = store.add_entity("paper", paper("Unknown date"))
    malformed = store.add_entity("paper", paper("Malformed", pmid="2", published_at="Spring 2020"))

    assert _published_column(kernel, unknown) is None
    assert _published_column(kernel, malformed) is None


def test_published_before_is_strict_and_skips_unknown_dates(store: SqliteCorpusStore) -> None:
    store.add_entity("paper", paper("Before", pmid="1", published_at="2020-01-01"))
    store.add_entity("paper", paper("Equal", pmid="2", published_at="2021-01-01"))
    store.add_entity("paper", paper("After", pmid="3", published_at="2022-01-01"))
    store.add_entity("paper", paper("Unknown", pmid="4"))

    assert store.count(kind="paper", published_before="2021-01-01") == 1
    assert store.count(kind="paper", published_before="2021-01-02") == 2
    page = store.page(kind="paper", published_before="2021-01-01")
    assert [row.payload["pmid"] for row in page] == ["1"]
    found = store.search("", published_before="2021-01-01")
    assert [row.payload["pmid"] for row in found] == ["1"]
    matched = store.search("Before", published_before="2021-01-01")
    assert [row.payload["pmid"] for row in matched] == ["1"]
    assert store.search("Equal", published_before="2021-01-01") == []


def test_published_at_is_normalized_to_a_date(
    store: SqliteCorpusStore, kernel: SqliteKernel
) -> None:
    entity_id = store.add_entity(
        "paper", paper("Timestamped", published_at="2020-05-01T10:30:00+03:00")
    )
    assert _published_column(kernel, entity_id) == "2020-05-01"


def test_published_before_pages_inside_a_topic(
    store: SqliteCorpusStore, kernel: SqliteKernel
) -> None:
    topic = create_topic(kernel, "Dated topic")
    store.add_entity("paper", paper("Old", pmid="1", published_at="2019-01-01"), topic_id=topic.id)
    store.add_entity("paper", paper("New", pmid="2", published_at="2022-01-01"), topic_id=topic.id)

    page = store.page(topic_id=topic.id, published_before="2020-01-01")
    assert [row.payload["pmid"] for row in page] == ["1"]


def test_published_before_rejects_a_malformed_date(store: SqliteCorpusStore) -> None:
    with pytest.raises(ValueError, match="published_before"):
        store.count(kind="paper", published_before="2021-13-40")
    with pytest.raises(ValueError, match="published_before"):
        store.page(kind="paper", published_before="yesterday")


def test_search_finds_one_word(store: SqliteCorpusStore) -> None:
    wanted = store.add_entity("paper", paper("Phagocytosis in retinal cells"))
    store.add_entity("paper", paper("Marine bacteria genomes"))

    found = store.search("phagocytosis")
    assert [entity.id for entity in found] == [wanted]


def test_search_requires_all_words(store: SqliteCorpusStore) -> None:
    both = store.add_entity("paper", paper("Alpha beta experiment"))
    store.add_entity("paper", paper("Alpha alone"))

    assert [entity.id for entity in store.search("alpha beta")] == [both]


def test_search_falls_back_to_or_when_and_is_empty(store: SqliteCorpusStore) -> None:
    first = store.add_entity("paper", paper("Alpha alone"))
    second = store.add_entity("paper", paper("Beta alone"))

    found = store.search("alpha beta")
    assert {entity.id for entity in found} == {first, second}


def test_search_is_case_insensitive_for_cyrillic(store: SqliteCorpusStore) -> None:
    wanted = store.add_entity("paper", paper("Ингибирование ROCK в эпителии"))

    assert [entity.id for entity in store.search("ингибирование")] == [wanted]


def test_punctuation_only_query_returns_empty(store: SqliteCorpusStore) -> None:
    store.add_entity("paper", paper("A paper"))
    assert store.search("!!!") == []


def test_empty_query_returns_recent_entities(store: SqliteCorpusStore) -> None:
    ids = [store.add_entity("paper", paper(f"Paper number {index}")) for index in range(3)]

    assert [entity.id for entity in store.search("")] == list(reversed(ids))


def test_search_filters_by_kind_and_topic(store: SqliteCorpusStore) -> None:
    wanted = store.add_entity("paper", paper("Alpha beta study"), topic_id="topic-a")
    other = store.add_entity("hypothesis", {"text": "Alpha beta hypothesis"}, topic_id="topic-b")

    assert [entity.id for entity in store.search("alpha", kind="paper")] == [wanted]
    assert [entity.id for entity in store.search("alpha", topic_id="topic-b")] == [other]
    assert store.search("alpha", kind="paper", topic_id="topic-b") == []


def test_by_topic_and_by_session_keep_insertion_order(store: SqliteCorpusStore) -> None:
    ids = [
        store.add_entity(
            "method", method(f"Method {index}"), topic_id="topic", session_id="session"
        )
        for index in range(3)
    ]
    store.add_entity(
        "method", method("Elsewhere"), topic_id="other-topic", session_id="other-session"
    )
    paper_id = store.add_entity("paper", paper("Topic paper"), topic_id="topic")

    assert [entity.id for entity in store.by_topic("topic")] == [*ids, paper_id]
    assert [entity.id for entity in store.by_topic("topic", kind="method")] == ids
    assert [entity.id for entity in store.by_session("session")] == ids


def test_links_to_walks_from_a_paper_to_its_hypotheses(store: SqliteCorpusStore) -> None:
    paper_id = store.add_entity("paper", paper("Cited"))
    claim_id = store.add_entity("claim", claim("Cited claim"))
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    store.link(
        claim_id,
        paper_id,
        "claim_of",
        justification="the claim quotes this paper",
        source="paper_id",
    )
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        justification="the claim supports the hypothesis",
        source="p1",
    )

    claim_links = store.links_to(paper_id, rel="claim_of")
    assert [link.src_id for link in claim_links] == [claim_id]
    hyp_links = store.links_to(claim_id, rel="supports")
    assert [link.src_id for link in hyp_links] == [hypothesis_id]
    assert store.links_to(paper_id, rel="supports") == []


def test_get_many_handles_more_ids_than_one_statement_allows(store: SqliteCorpusStore) -> None:
    ids = [f"missing-{index}" for index in range(1200)]
    assert store.get_many(ids) == {}


def test_add_entity_registers_its_names(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    node = store.add_entity(
        "entity",
        canonical_payload("entity", {"type": "gene", "label": "TP53", "aliases": ["p53"]}),
    )
    assert store.names_of_entity(node) == ["p53", "tp53"]
    assert store.find_entities_by_names("gene", ["tp53", "missing"]) == {"tp53": node}
    assert store.find_entities_by_names("disease", ["tp53"]) == {}


def test_all_entity_names_lists_every_indexed_name(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    first = store.add_entity(
        "entity",
        canonical_payload("entity", {"type": "gene", "label": "TP53", "aliases": ["p53"]}),
    )
    second = store.add_entity(
        "entity", canonical_payload("entity", {"type": "disease", "label": "cancer"})
    )
    assert store.all_entity_names() == [
        ("disease", "cancer", second),
        ("gene", "p53", first),
        ("gene", "tp53", first),
    ]


def test_the_same_name_is_refused_under_one_type(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    store.add_entity("entity", canonical_payload("entity", {"type": "gene", "label": "TP53"}))
    with pytest.raises(DuplicateKeyError, match="name"):
        store.add_entity("entity", canonical_payload("entity", {"type": "gene", "label": "tp53"}))


def test_a_name_conflict_rolls_back_the_whole_entity(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    store.add_entity("entity", canonical_payload("entity", {"type": "gene", "label": "TP53"}))
    before = store.count(kind="entity")
    with pytest.raises(DuplicateKeyError):
        store.add_entity(
            "entity",
            canonical_payload("entity", {"type": "gene", "label": "BRCA1", "aliases": ["tp53"]}),
        )
    assert store.count(kind="entity") == before
    assert store.find_entities_by_names("gene", ["brca1"]) == {}


def test_update_payload_replaces_entity_names(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    node = store.add_entity(
        "entity",
        canonical_payload("entity", {"type": "gene", "label": "TP53", "aliases": ["p53"]}),
    )
    store.update_payload(
        node, canonical_payload("entity", {"type": "gene", "label": "TP53", "aliases": ["TRP53"]})
    )
    assert store.names_of_entity(node) == ["tp53", "trp53"]
    store.add_entity("entity", canonical_payload("entity", {"type": "gene", "label": "p53"}))


def test_update_payload_name_conflict_names_the_owner_and_rolls_back(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    node = store.add_entity(
        "entity", canonical_payload("entity", {"type": "gene", "label": "TP53"})
    )
    other = store.add_entity(
        "entity", canonical_payload("entity", {"type": "gene", "label": "BRCA1"})
    )
    original = store.get(node)
    assert original is not None
    with pytest.raises(ValidationError, match="already belongs to") as excinfo:
        store.update_payload(
            node,
            canonical_payload("entity", {"type": "gene", "label": "New", "aliases": ["brca1"]}),
        )
    assert other in str(excinfo.value)
    updated = store.get(node)
    assert updated is not None
    assert updated.payload == original.payload
    assert store.names_of_entity(node) == ["tp53"]


def test_update_payload_syncs_the_curie_key_in_both_directions(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    payload = canonical_payload("entity", {"type": "gene", "label": "TP53", "curie": "HGNC:11998"})
    key = identity_key("entity", payload)
    node = store.add_entity("entity", payload, dedupe_key=key)
    assert store.find_by_dedupe_key(key) is not None

    store.update_payload(node, canonical_payload("entity", {"type": "gene", "label": "TP53"}))
    assert store.find_by_dedupe_key(key) is None

    store.update_payload(node, payload)
    found = store.find_by_dedupe_key(key)
    assert found is not None
    assert found.id == node


def test_link_stores_temporal_bounds(store: SqliteCorpusStore) -> None:
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    claim_id = store.add_entity("claim", claim("C"))
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        justification="why",
        source="p1",
        valid_from="2020-01-01",
        valid_to="2020-06-30",
    )

    (link,) = store.links_of(hypothesis_id)
    assert (link.valid_from, link.valid_to) == ("2020-01-01", "2020-06-30")
    (version,) = store.link_versions(hypothesis_id, claim_id, "supports")
    assert (version.valid_from, version.valid_to) == ("2020-01-01", "2020-06-30")


@pytest.mark.parametrize("field", ["valid_from", "valid_to"])
@pytest.mark.parametrize("day", ["2026-13-01", "2026-1-1"])
def test_link_refuses_a_malformed_day(store: SqliteCorpusStore, field: str, day: str) -> None:
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    claim_id = store.add_entity("claim", claim("C"))
    with pytest.raises(ValidationError, match=field):
        store.link(
            hypothesis_id,
            claim_id,
            "supports",
            justification="why",
            source="p1",
            **{field: day},
        )


def test_link_refuses_valid_to_before_valid_from(store: SqliteCorpusStore) -> None:
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    claim_id = store.add_entity("claim", claim("C"))
    with pytest.raises(ValidationError, match="valid_to"):
        store.link(
            hypothesis_id,
            claim_id,
            "supports",
            justification="why",
            source="p1",
            valid_from="2020-06-01",
            valid_to="2020-01-01",
        )


def test_closing_appends_a_version_and_keeps_the_open_one(store: SqliteCorpusStore) -> None:
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    claim_id = store.add_entity("claim", claim("C"))
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        justification="why",
        source="p1",
        valid_from="2020-01-01",
    )
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        justification="why",
        source="p1",
        valid_from="2020-01-01",
        valid_to="2020-07-01",
    )
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        justification="why",
        source="p1",
        valid_from="2020-01-01",
        valid_to="2020-07-01",
    )

    versions = store.link_versions(hypothesis_id, claim_id, "supports")
    assert [version.version for version in versions] == [1, 2]
    assert versions[0].valid_to is None
    assert (versions[1].valid_from, versions[1].valid_to) == ("2020-01-01", "2020-07-01")
    (current,) = store.links_of(hypothesis_id)
    assert current.valid_to == "2020-07-01"


def test_as_of_uses_a_half_open_interval(store: SqliteCorpusStore) -> None:
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    claim_id = store.add_entity("claim", claim("C"))
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        justification="why",
        source="p1",
        valid_from="2020-01-01",
        valid_to="2020-06-30",
    )

    assert store.links_of(hypothesis_id, as_of="2020-01-01")
    assert store.links_of(hypothesis_id, as_of="2020-06-29")
    assert store.links_of(hypothesis_id, as_of="2020-06-30") == []


def test_as_of_excludes_undated_edges_but_keeps_open_dated_ones(store: SqliteCorpusStore) -> None:
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    undated = store.add_entity("claim", claim("Undated"))
    open_dated = store.add_entity("claim", claim("Open"))
    store.link(hypothesis_id, undated, "supports", justification="why", source="p1")
    store.link(
        hypothesis_id,
        open_dated,
        "supports",
        justification="why",
        source="p1",
        valid_from="2020-01-01",
    )

    assert {link.dst_id for link in store.links_of(hypothesis_id)} == {undated, open_dated}
    assert [link.dst_id for link in store.links_of(hypothesis_id, as_of="2025-01-01")] == [
        open_dated
    ]


def test_links_to_honours_as_of(store: SqliteCorpusStore) -> None:
    hypothesis_id = store.add_entity("hypothesis", {"text": "H"})
    claim_id = store.add_entity("claim", claim("C"))
    store.link(
        hypothesis_id,
        claim_id,
        "supports",
        justification="why",
        source="p1",
        valid_from="2020-01-01",
        valid_to="2020-06-30",
    )

    assert store.links_to(claim_id, as_of="2020-06-29")
    assert store.links_to(claim_id, as_of="2020-06-30") == []


def test_as_of_refuses_a_malformed_day(store: SqliteCorpusStore) -> None:
    with pytest.raises(ValidationError, match="as_of"):
        store.links_of("anything", as_of="2026-1-1")
    with pytest.raises(ValidationError, match="as_of"):
        store.links_to("anything", as_of="2026-13-01")


# --- WS3-b: lexical index over claims and papers ---------------------------


def claim_with(text: str, quote: str, paper_id: str = "p1") -> dict[str, Any]:
    return {
        "text": text,
        "paper_id": paper_id,
        "locator": "section:Results",
        "quote": quote,
        "quote_offsets": [0, len(quote)],
    }


def test_find_claims_ranks_the_claim_whose_text_answers(store: SqliteCorpusStore) -> None:
    wanted = store.add_entity(
        "claim", claim_with("Platelets were cleared within an hour.", "80% cleared in an hour.")
    )
    store.add_entity("claim", claim_with("Platelet counts stayed stable.", "Counts were normal."))

    assert [entity.id for entity in store.find_claims("platelets cleared hour")] == [wanted]


def test_find_claims_falls_back_to_any_word(store: SqliteCorpusStore) -> None:
    first = store.add_entity("claim", claim_with("Probiotic response.", "Response improved."))
    second = store.add_entity("claim", claim_with("Adverse events.", "Events were mild."))

    found = store.find_claims("probiotic events")
    assert {entity.id for entity in found} == {first, second}


def test_find_claims_filters_by_paper(store: SqliteCorpusStore) -> None:
    mine = store.add_entity("claim", claim_with("Glucose fell.", "Glucose fell.", paper_id="p1"))
    store.add_entity("claim", claim_with("Glucose rose.", "Glucose rose.", paper_id="p2"))

    assert [entity.id for entity in store.find_claims("glucose", paper_id="p1")] == [mine]
    assert store.find_claims("glucose", paper_id="p3") == []


def test_find_claims_skips_papers_and_methods(store: SqliteCorpusStore) -> None:
    wanted = store.add_entity("claim", claim_with("Ketone bodies.", "Ketone bodies."))
    store.add_entity("paper", paper("Ketone bodies in tumours"))
    store.add_entity("method", method("Ketone bodies assay"))

    assert [entity.id for entity in store.find_claims("ketone")] == [wanted]


def test_find_claims_respects_limit_and_empty_query(store: SqliteCorpusStore) -> None:
    for index in range(3):
        store.add_entity("claim", claim_with(f"Glucose result {index}.", f"Glucose {index}."))

    assert len(store.find_claims("glucose", limit=2)) == 2
    assert store.find_claims("glucose", limit=0) == []
    assert store.find_claims("   ") == []
    assert store.find_claims("!!!") == []


def test_find_papers_searches_title_and_abstract(store: SqliteCorpusStore) -> None:
    by_title = store.add_entity("paper", paper("Probiotics in psoriatic arthritis"))
    by_abstract = store.add_entity(
        "paper", paper("A trial of supplements", abstract="Zonulin fell in the probiotic arm.")
    )

    assert [entity.id for entity in store.find_papers("probiotic")] == [by_title, by_abstract]
    assert [entity.id for entity in store.find_papers("zonulin")] == [by_abstract]


def test_find_papers_prefers_a_title_match(store: SqliteCorpusStore) -> None:
    body = store.add_entity(
        "paper", paper("Unrelated title", abstract="Ketone bodies were measured.")
    )
    head = store.add_entity("paper", paper("Ketone bodies in tumours"))

    assert [entity.id for entity in store.find_papers("ketone bodies")] == [head, body]


def test_find_claims_expands_a_long_form_through_the_name_index(store: SqliteCorpusStore) -> None:
    wanted = store.add_entity("claim", claim_with("HDL-cholesterol rose.", "HDL-cholesterol rose."))
    store.add_entity(
        "entity",
        canonical_payload(
            "entity",
            {
                "type": "concept",
                "label": "high-density lipoprotein",
                "aliases": ["HDL-cholesterol"],
            },
        ),
    )

    assert [entity.id for entity in store.find_claims("high-density lipoprotein")] == [wanted]


def test_find_claims_needs_the_entity_to_expand_a_long_form(store: SqliteCorpusStore) -> None:
    store.add_entity("claim", claim_with("HDL-cholesterol rose.", "HDL-cholesterol rose."))

    assert store.find_claims("high-density lipoprotein") == []


def test_find_claims_reads_a_greek_abbreviation_as_a_latin_name(store: SqliteCorpusStore) -> None:
    wanted = store.add_entity(
        "claim", claim_with("βHB depletion in murine cells.", "βHB depletion in murine cells.")
    )
    store.add_entity(
        "entity",
        canonical_payload(
            "entity",
            {
                "type": "chemical",
                "label": "β-hydroxybutyrate",
                "aliases": ["βHB"],
            },
        ),
    )

    assert [entity.id for entity in store.find_claims("beta-hydroxybutyrate")] == [wanted]


def test_find_papers_expands_a_long_form_too(store: SqliteCorpusStore) -> None:
    wanted = store.add_entity("paper", paper("T2DM risk factors in mice"))
    store.add_entity(
        "entity",
        canonical_payload(
            "entity",
            {"type": "disease", "label": "type 2 diabetes mellitus", "aliases": ["T2DM"]},
        ),
    )

    assert [entity.id for entity in store.find_papers("type 2 diabetes mellitus")] == [wanted]


# --- pass 16.A: one ranked page + the cached name snapshot ----------------


def _ids(page: Any) -> list[str]:
    return [hit.id for hit in page.hits]


def _decode_cursor(cursor: str) -> dict[str, Any]:
    raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
    return json.loads(raw)


def _encode_cursor(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def test_names_snapshot_is_cached_until_the_epoch_bumps(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    first = store.names_snapshot()
    assert store.names_snapshot() is first
    assert kernel.names_snapshot() is first
    assert first.index() is first.index()
    assert first.index(min_chars=3) is first.index(min_chars=3)
    assert first.index(min_chars=3) is not first.index()

    node = store.add_entity(
        "entity",
        canonical_payload("entity", {"type": "gene", "label": "TP53", "aliases": ["p53"]}),
    )
    second = store.names_snapshot()
    assert second is not first
    assert second.epoch > first.epoch
    assert ("gene", "tp53", node) in second.names
    assert ("gene", "tp53", node) not in first.names
    assert second.synonyms == synonyms(store.all_entity_names())
    assert second.index(min_chars=3).owners_of("p53") == frozenset({node})
    assert first.index(min_chars=3).owners_of("p53") == frozenset()


def test_all_entity_names_still_returns_plain_values(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    store.add_entity(
        "entity", canonical_payload("entity", {"type": "gene", "label": "TP53", "aliases": ["p53"]})
    )
    assert store.all_entity_names() == list(store.names_snapshot().names)


def test_search_page_prefers_the_all_words_tier(store: SqliteCorpusStore) -> None:
    first = store.add_entity(
        "claim", claim_with("Probiotic response improved.", "Probiotic response improved.")
    )
    store.add_entity("claim", claim_with("Adverse events were mild.", "Adverse events were mild."))

    page = store.search_page("probiotic", kind="claim")

    assert _ids(page) == [first]
    assert page.hits[0].kind == "claim"
    assert page.hits[0].title == "Probiotic response improved."
    assert page.hits[0].snippet == "Probiotic response improved."
    assert page.next_cursor is None


def test_search_page_falls_back_to_the_any_word_tier(store: SqliteCorpusStore) -> None:
    first = store.add_entity(
        "claim", claim_with("Probiotic response improved.", "Probiotic response improved.")
    )
    second = store.add_entity(
        "claim", claim_with("Adverse events were mild.", "Adverse events were mild.")
    )

    page = store.search_page("probiotic events", kind="claim")

    assert set(_ids(page)) == {first, second}
    assert len(page.hits) == 2


def test_search_page_expands_entity_synonyms_in_the_second_tier(store: SqliteCorpusStore) -> None:
    wanted = store.add_entity("claim", claim_with("HDL-cholesterol rose.", "HDL-cholesterol rose."))
    store.add_entity(
        "entity",
        canonical_payload(
            "entity",
            {
                "type": "concept",
                "label": "high-density lipoprotein",
                "aliases": ["HDL-cholesterol"],
            },
        ),
    )

    assert _ids(store.search_page("high-density lipoprotein", kind="claim")) == [wanted]


def test_search_page_orders_ties_by_id(store: SqliteCorpusStore) -> None:
    ids = [
        store.add_entity("claim", claim_with("Stable glucose result.", "Stable glucose result."))
        for _ in range(3)
    ]

    page = store.search_page("stable", kind="claim")

    assert _ids(page) == sorted(ids)
    assert len({hit.score for hit in page.hits}) == 1


def test_search_page_keyset_pages_are_complete_and_disjoint(store: SqliteCorpusStore) -> None:
    ids = [
        store.add_entity(
            "claim", claim_with("Repeated glucose result.", "Repeated glucose result.")
        )
        for _ in range(6)
    ]
    full = _ids(store.search_page("repeated", kind="claim", limit=200))

    seen: list[str] = []
    cursor: str | None = None
    for _ in range(10):
        page = store.search_page("repeated", kind="claim", limit=2, cursor=cursor)
        seen.extend(_ids(page))
        cursor = page.next_cursor
        if cursor is None:
            break
    else:
        pytest.fail("pagination never terminated")

    assert seen == full == sorted(ids)
    assert len(seen) == len(set(seen))


def test_search_page_cursor_expires_after_a_corpus_write(store: SqliteCorpusStore) -> None:
    for _ in range(6):
        store.add_entity("claim", claim_with("Alpha beta result.", "Alpha beta result."))
    first = store.search_page("alpha", kind="claim", limit=2)
    assert first.next_cursor is not None

    store.add_entity("claim", claim_with("Alpha beta later.", "Alpha beta later."))

    with pytest.raises(ValidationError, match="cursor"):
        store.search_page("alpha", kind="claim", limit=2, cursor=first.next_cursor)


def test_search_page_rejects_a_bad_cursor_even_without_word_tokens(
    store: SqliteCorpusStore,
) -> None:
    with pytest.raises(ValidationError, match="cursor"):
        store.search_page("!!!", kind="claim", cursor="garbage")


def test_search_page_refuses_to_mint_an_overlong_cursor() -> None:
    with pytest.raises(ValidationError, match="cursor"):
        _make_cursor("alpha", "claim", 0, 0.0, "x" * 300, 0)


def test_search_page_rejects_a_cursor_tier_the_query_never_built(
    store: SqliteCorpusStore,
) -> None:
    store.add_entity("claim", claim_with("Glucose fell.", "Glucose fell."))
    crafted = _make_cursor("glucose", "claim", 1, 0.0, "some-id", 0)

    with pytest.raises(ValidationError, match="cursor"):
        store.search_page("glucose", kind="claim", cursor=crafted)


def test_search_page_has_no_cursor_on_the_last_page(store: SqliteCorpusStore) -> None:
    store.add_entity("claim", claim_with("Sparse glucose result.", "Sparse glucose result."))
    page = store.search_page("sparse", kind="claim", limit=5)
    assert page.next_cursor is None


def test_search_page_keyset_pages_work_in_the_or_tier(store: SqliteCorpusStore) -> None:
    first = store.add_entity("claim", claim_with("Alpha beta one.", "Alpha beta one."))
    second = store.add_entity("claim", claim_with("Gamma delta two.", "Gamma delta two."))
    third = store.add_entity("claim", claim_with("Alpha gamma three.", "Alpha gamma three."))
    query = "alpha beta gamma delta"
    full = _ids(store.search_page(query, kind="claim", limit=200))
    assert set(full) == {first, second, third}

    seen: list[str] = []
    cursor: str | None = None
    for _ in range(10):
        page = store.search_page(query, kind="claim", limit=1, cursor=cursor)
        seen.extend(_ids(page))
        cursor = page.next_cursor
        if cursor is None:
            break
    else:
        pytest.fail("pagination never terminated")

    assert seen == full
    assert len(seen) == len(set(seen))

    first_page = store.search_page(query, kind="claim", limit=1)
    assert first_page.next_cursor is not None
    assert _decode_cursor(first_page.next_cursor)["t"] == 1
    following = store.search_page(query, kind="claim", limit=1, cursor=first_page.next_cursor)
    assert _ids(following) == [full[1]]


def test_search_page_cursor_encodes_the_tier_and_query(store: SqliteCorpusStore) -> None:
    store.add_entity("claim", claim_with("Alpha beta one.", "Alpha beta one."))
    store.add_entity("claim", claim_with("Gamma delta two.", "Gamma delta two."))
    first = store.search_page("alpha beta gamma delta", kind="claim", limit=1)

    assert first.next_cursor is not None
    assert len(first.next_cursor) <= 512
    payload = _decode_cursor(first.next_cursor)
    assert set(payload) >= {"v", "t", "s", "i", "k", "q", "d"}
    assert payload["t"] == 1
    assert payload["k"] == "claim"
    assert payload["i"] == first.hits[0].id
    assert payload["s"] == first.hits[0].score

    second = store.search_page(
        "alpha beta gamma delta", kind="claim", limit=1, cursor=first.next_cursor
    )
    assert _ids(second)
    assert not (set(_ids(second)) & set(_ids(first)))


def test_search_page_rejects_tampered_and_mismatched_cursors(store: SqliteCorpusStore) -> None:
    store.add_entity("claim", claim_with("Alpha beta one.", "Alpha beta one."))
    store.add_entity("claim", claim_with("Alpha beta two.", "Alpha beta two."))
    first = store.search_page("alpha", kind="claim", limit=1)
    assert first.next_cursor is not None

    tampered = dict(_decode_cursor(first.next_cursor))
    tampered["i"] = "not-the-last-id"
    with pytest.raises(ValidationError, match="cursor"):
        store.search_page("alpha", kind="claim", limit=1, cursor=_encode_cursor(tampered))

    with pytest.raises(ValidationError, match="cursor"):
        store.search_page("beta", kind="claim", limit=1, cursor=first.next_cursor)

    with pytest.raises(ValidationError, match="cursor"):
        store.search_page("alpha", kind="paper", limit=1, cursor=first.next_cursor)

    for bad in ("!!!", "a" * 513, "", "eyJ2IjoxfQ"):
        with pytest.raises(ValidationError, match="cursor"):
            store.search_page("alpha", kind="claim", limit=1, cursor=bad)


def test_search_page_validates_limit_and_kind(store: SqliteCorpusStore) -> None:
    assert store.search_page("nothing", kind="claim", limit=200).hits == ()
    assert store.search_page("nothing", kind="claim", limit=1).hits == ()
    for bad in (0, -1, 201, True, 1.5):
        with pytest.raises(ValidationError, match="limit"):
            store.search_page("glucose", kind="claim", limit=bad)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="kind"):
        store.search_page("glucose", kind="claims")  # type: ignore[arg-type]


def test_search_page_without_word_tokens_is_empty(store: SqliteCorpusStore) -> None:
    store.add_entity("claim", claim_with("Glucose result.", "Glucose result."))
    for query in ("", "   ", "!!!", "*", "["):
        page = store.search_page(query, kind="claim")
        assert page.hits == ()
        assert page.next_cursor is None


def test_search_page_degrades_to_an_empty_page_on_broken_fts(
    store: SqliteCorpusStore, kernel: SqliteKernel
) -> None:
    store.add_entity("claim", claim_with("Glucose result.", "Glucose result."))
    with kernel.write_transaction() as conn:
        conn.execute("DROP TABLE corpus_claims_fts")
    page = store.search_page("glucose", kind="claim")
    assert page.hits == ()
    assert page.next_cursor is None


def test_search_page_ranks_papers_with_a_singular_kind(store: SqliteCorpusStore) -> None:
    paper_id = store.add_entity(
        "paper", paper("Ketone bodies in tumours", abstract="Ketone bodies were measured.")
    )
    page = store.search_page("ketone", kind="paper")

    assert _ids(page) == [paper_id]
    assert page.hits[0].kind == "paper"
    assert page.hits[0].title == "Ketone bodies in tumours"
    assert page.hits[0].snippet == "Ketone bodies were measured."


def test_find_claims_and_find_papers_are_unchanged(store: SqliteCorpusStore) -> None:
    claim_id = store.add_entity("claim", claim_with("Glucose fell.", "Glucose fell."))
    paper_id = store.add_entity("paper", paper("Glucose in tumours"))

    assert [entity.id for entity in store.find_claims("glucose")] == [claim_id]
    assert [entity.id for entity in store.find_papers("glucose")] == [paper_id]


# --- pass 16.B1: orientation counts over claim_index ---------------------


def _faceted_claim(
    text: str,
    paper_id: str,
    *,
    outcome_class: str | None = None,
    study_type: str | None = None,
) -> dict[str, Any]:
    facets: dict[str, str] = {
        "system": "tumour",
        "intervention": "drug",
        "outcome": "growth",
        "direction": "decrease",
    }
    if outcome_class is not None:
        facets["outcome_class"] = outcome_class
    if study_type is not None:
        facets["study_type"] = study_type
    return {
        "text": text,
        "paper_id": paper_id,
        "locator": "section:Results",
        "quote": text,
        "quote_offsets": [0, len(text)],
        "facets": facets,
    }


def test_overview_is_zero_on_an_empty_corpus(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)

    assert store.overview() == {"papers": 0, "claims": 0, "topics": 0, "groups": []}


def test_overview_groups_claims_in_stable_order(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    paper_id = store.add_entity("paper", paper("Overview paper"))
    store.add_topic("t-bio", title="Bio", question="Q", created_at="2026-01-01")
    store.add_topic("t-neuro", title="Neuro", question="Q", created_at="2026-01-01", domain="neuro")
    for index, (text, topic_id, outcome_class, study_type) in enumerate(
        (
            ("Neuro glucose trial", "t-neuro", "glucose", "rct"),
            ("Bio blank facets", "t-bio", None, None),
            ("Bio glucose trial one", "t-bio", "glucose", "rct"),
            ("Bio glucose trial two", "t-bio", "glucose", "rct"),
        )
    ):
        store.add_entity(
            "claim",
            _faceted_claim(text, paper_id, outcome_class=outcome_class, study_type=study_type),
            topic_id=topic_id,
            dedupe_key=f"overview-{index}",
        )

    overview = store.overview()

    assert overview == {
        "papers": 1,
        "claims": 4,
        "topics": 2,
        "groups": [
            {"domain": "biomed", "outcome_class": None, "study_type": None, "claims": 1},
            {"domain": "biomed", "outcome_class": "glucose", "study_type": "rct", "claims": 2},
            {"domain": "neuro", "outcome_class": "glucose", "study_type": "rct", "claims": 1},
        ],
    }
    assert sum(group["claims"] for group in overview["groups"]) == overview["claims"]
    keys = [(g["domain"], g["outcome_class"], g["study_type"]) for g in overview["groups"]]
    assert keys == sorted(keys, key=lambda item: tuple("" if v is None else v for v in item))

"""Tests for canonical identity: one paper, one node; one span, one claim."""

from __future__ import annotations

from dataclasses import replace

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.kernel import DuplicateKeyError, SqliteKernel
from lise.models import (
    Claim,
    Paper,
    ValidationError,
    canonical_identifiers,
    canonical_payload,
    identity_key,
    normalize_identifier,
)
from lise.service import attach_claim, attach_paper, list_entities


def _paper(**overrides: object) -> Paper:
    fields: dict[str, object] = {
        "title": "ROCK inhibition in the retinal pigment epithelium",
        "authors": ("Doe J",),
        "year": 2026,
        "doi": "10.1000/XYZ",
    }
    fields.update(overrides)
    return Paper(**fields)  # type: ignore[arg-type]


def _claim(paper_id: str) -> Claim:
    quote = "ROCK inhibition raised phagocytosis"
    return Claim(
        text=quote,
        paper_id=paper_id,
        locator="p.3:fig2",
        quote=quote,
        quote_offsets=(0, len(quote)),
    )


def test_doi_is_case_insensitive_and_urls_are_stripped() -> None:
    assert normalize_identifier("doi", "10.1000/XYZ") == "10.1000/xyz"
    assert normalize_identifier("doi", "https://doi.org/10.1000/XYZ") == "10.1000/xyz"
    assert normalize_identifier("doi", "doi:10.1000/XYZ") == "10.1000/xyz"
    assert normalize_identifier("doi", "   ") is None


def test_pmcid_gets_the_pmc_prefix() -> None:
    assert normalize_identifier("pmcid", "12345") == "PMC12345"
    assert normalize_identifier("pmcid", "pmc12345") == "PMC12345"


def test_openalex_ids_lose_their_url() -> None:
    assert normalize_identifier("openalex_id", "https://openalex.org/w123") == "W123"
    assert normalize_identifier("openalex_id", "w123") == "W123"


def test_canonical_identifiers_follow_priority_order() -> None:
    identifiers = canonical_identifiers({"doi": "10.1/A", "pmid": "42", "pmcid": None})
    assert list(identifiers) == ["pmid", "doi"]
    assert identifiers["doi"] == "10.1/a"


def test_identity_key_of_a_paper_uses_its_best_identifier() -> None:
    assert identity_key("paper", {"pmid": "42", "doi": "10.1/a"}) == "paper:pmid:42"
    assert identity_key("paper", {"doi": "10.1/A"}) == "paper:doi:10.1/a"


def test_identity_key_of_a_claim_binds_the_span_and_the_assertion() -> None:
    one = identity_key("claim", {"citation_token": "cabc", "text": "ROCK raises it"})
    two = identity_key("claim", {"citation_token": "cabc", "text": "ROCK lowers it"})
    three = identity_key("claim", {"citation_token": "cabc", "text": "  ROCK   raises it "})
    assert one is not None and one.startswith("claim:cabc:")
    assert one != two
    assert one == three
    assert identity_key("claim", {}) is None


def test_methods_and_hypotheses_have_no_natural_identity() -> None:
    assert identity_key("method", {"description": "d"}) is None
    assert identity_key("hypothesis", {"text": "h"}) is None


def test_the_same_paper_attached_twice_is_one_node(kernel: SqliteKernel) -> None:
    first = attach_paper(kernel, _paper(), session_id="s1")
    second = attach_paper(kernel, _paper(doi="https://doi.org/10.1000/xyz"), session_id="s2")
    assert first == second
    assert len(list_entities(kernel, kind="paper")) == 1


def test_a_paper_found_by_a_different_identifier_is_reused(kernel: SqliteKernel) -> None:
    first = attach_paper(kernel, _paper(doi="10.1000/xyz", pmid="123"), session_id="s1")
    second = attach_paper(kernel, _paper(doi="10.1000/xyz"), session_id="s2")
    assert first == second


def test_the_database_refuses_a_second_row_for_the_same_paper(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    entity = kernel.corpus().get(paper_id)
    assert entity is not None
    with pytest.raises(DuplicateKeyError):
        kernel.corpus().add_entity(
            "paper",
            canonical_payload(
                "paper", {"title": "Other", "authors": ["A"], "year": 2026, "doi": "10.1000/xyz"}
            ),
            dedupe_key="paper:doi:10.1000/xyz",
        )


def test_the_same_span_attached_twice_is_one_claim(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    first = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    second = attach_claim(kernel, _claim(paper_id), session_id="s2", require_artifact=False)
    assert first == second
    assert len(list_entities(kernel, kind="claim")) == 1


def test_a_different_span_is_a_different_claim(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    first = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    quote = "ROCK inhibition raised phagocytosis"
    second = attach_claim(
        kernel,
        replace(_claim(paper_id), quote_offsets=(1, 1 + len(quote))),
        session_id="s1",
        require_artifact=False,
    )
    assert first != second
    assert len(list_entities(kernel, kind="claim")) == 2


def test_paper_identifiers_are_indexed(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    corpus = kernel.corpus()
    assert corpus.identifiers_of(paper_id) == {"doi": "10.1000/xyz"}
    assert corpus.resolve_paper({"doi": "10.1000/xyz"}) == paper_id
    assert corpus.resolve_paper({"doi": "10.9999/missing"}) is None


def test_update_payload_drops_a_removed_identifier(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(pmid="111"), session_id="s1")
    corpus = kernel.corpus()
    assert corpus.resolve_paper({"pmid": "111"}) == paper_id
    corpus.update_payload(
        paper_id,
        canonical_payload(
            "paper",
            {"title": "T", "authors": ["A"], "year": 2026, "doi": "10.1000/xyz"},
        ),
    )
    assert corpus.resolve_paper({"pmid": "111"}) is None
    assert corpus.identifiers_of(paper_id) == {"doi": "10.1000/xyz"}


def test_update_payload_refuses_an_identifier_of_another_paper(kernel: SqliteKernel) -> None:
    attach_paper(kernel, _paper(doi="10.1/first"), session_id="s1")
    second = attach_paper(kernel, _paper(doi="10.1/second"), session_id="s1")
    with pytest.raises(ValidationError, match="already belongs"):
        kernel.corpus().update_payload(
            second,
            canonical_payload(
                "paper",
                {"title": "T", "authors": ["A"], "year": 2026, "doi": "10.1/first"},
            ),
        )


def test_update_payload_rekeys_a_paper_that_gained_an_identifier(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(doi="10.1/rekey"), session_id="s1")
    corpus = kernel.corpus()
    assert corpus.find_by_dedupe_key("paper:doi:10.1/rekey") is not None
    corpus.update_payload(
        paper_id,
        canonical_payload(
            "paper",
            {
                "title": "T",
                "authors": ["A"],
                "year": 2026,
                "doi": "10.1/rekey",
                "pmid": "222",
            },
        ),
    )
    assert corpus.find_by_dedupe_key("paper:pmid:222") is not None
    assert corpus.resolve_paper({"pmid": "222"}) == paper_id


def test_pmid_prefix_is_normalized() -> None:
    assert normalize_identifier("pmid", "PMID: 12345") == "12345"
    assert normalize_identifier("pmid", "pmid 12345") == "12345"
    assert normalize_identifier("pmid", "12345") == "12345"
    assert normalize_identifier("pmid", "pmid-Paper") == "pmid-Paper"


def test_attach_paper_enriches_a_known_paper(kernel: SqliteKernel) -> None:
    store = InMemoryArtifactStore()
    first = attach_paper(kernel, _paper(doi="10.1000/enrich"), session_id="s1")
    second = attach_paper(
        kernel,
        _paper(doi="10.1000/enrich", pmid="777"),
        session_id="s2",
        artifact_store=store,
        artifact_text="Full text of the paper.",
    )
    assert first == second
    entity = kernel.corpus().get(first)
    assert entity is not None
    assert entity.payload["pmid"] == "777"
    assert entity.payload["artifact_sha256"]
    assert kernel.corpus().find_by_dedupe_key("paper:pmid:777") is not None
    assert kernel.corpus().resolve_paper({"pmid": "777"}) == first


def test_two_assertions_on_one_span_are_two_claims(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(doi="10.1000/two"), session_id="s1")
    quote = "ROCK raised phagocytosis and reduced apoptosis."
    first = attach_claim(
        kernel,
        Claim("ROCK raises phagocytosis", paper_id, "p1", quote, (0, len(quote))),
        session_id="s1",
        require_artifact=False,
    )
    second = attach_claim(
        kernel,
        Claim("ROCK lowers apoptosis", paper_id, "p1", quote, (0, len(quote))),
        session_id="s1",
        require_artifact=False,
    )
    assert first != second
    assert len(list_entities(kernel, kind="claim")) == 2


def test_split_identity_does_not_fail_the_ingest(kernel: SqliteKernel) -> None:
    first = attach_paper(kernel, _paper(doi="10.1/split"), session_id="s1")
    second = attach_paper(kernel, _paper(doi=None, pmid="555"), session_id="s1")
    assert first != second

    merged = attach_paper(kernel, _paper(doi="10.1/split", pmid="555"), session_id="s1")
    assert merged == first
    # The identifier was not stolen from the other node: merging is a human call.
    assert kernel.corpus().resolve_paper({"pmid": "555"}) == second
    with kernel.locked() as conn:
        row = conn.execute(
            "SELECT detail FROM audit WHERE action = 'attach_paper' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    assert "identity conflicts" in row["detail"]

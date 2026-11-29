"""The payload rules: identifiers, quotes, offsets and the size budget."""

from __future__ import annotations

import json
from typing import Any

import pytest

from lise.models import (
    ANALYSIS_SCOPES,
    MAX_ENTITY_ALIASES,
    MAX_FACET_CHARS,
    MAX_PAYLOAD_BYTES,
    MAX_QUOTE_CHARS,
    OUTCOME_CLASSES,
    OUTCOME_POLARITY,
    CorpusEntity,
    ValidationError,
    canonical_entity_names,
    canonical_payload,
    citation_token,
    effect_of,
    identity_key,
    normalize_curie,
    normalize_entity_name,
    normalize_identifier,
    payload_size,
)


def paper_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "title": "ROCK inhibition in the retinal pigment epithelium",
        "authors": ["A. Author", "B. Author"],
        "year": 2024,
        "doi": "10.1000/xyz",
    }
    payload.update(overrides)
    return payload


def claim_payload(**overrides: Any) -> dict[str, Any]:
    quote = "ROCK inhibition raised phagocytosis"
    payload: dict[str, Any] = {
        "text": "ROCK inhibition raises RPE phagocytosis",
        "paper_id": "p1",
        "locator": "section:Results#p3",
        "quote": quote,
        "quote_offsets": [10, 10 + len(quote)],
    }
    payload.update(overrides)
    return payload


def test_unknown_kind_is_refused() -> None:
    with pytest.raises(ValidationError, match="unknown corpus entity kind"):
        canonical_payload("experiment_note", {})


def test_paper_needs_an_identifier() -> None:
    with pytest.raises(ValidationError, match="at least one identifier"):
        canonical_payload("paper", paper_payload(doi=None, pmid=None, pmcid=None, openalex_id=None))


def test_paper_blank_identifiers_become_none() -> None:
    body = canonical_payload("paper", paper_payload(doi="  ", pmid=" 123 "))
    assert body["doi"] is None
    assert body["pmid"] == "123"


def test_paper_year_is_bounded() -> None:
    with pytest.raises(ValidationError, match=r"outside 1500\.\.2100"):
        canonical_payload("paper", paper_payload(year=1499))
    with pytest.raises(ValidationError, match=r"outside 1500\.\.2100"):
        canonical_payload("paper", paper_payload(year=2101))


def test_paper_year_must_be_an_integer() -> None:
    with pytest.raises(ValidationError, match="year must be an integer"):
        canonical_payload("paper", paper_payload(year="2024"))


def test_paper_needs_an_author() -> None:
    with pytest.raises(ValidationError, match="at least one author"):
        canonical_payload("paper", paper_payload(authors=[]))


def test_paper_source_is_a_known_adapter() -> None:
    with pytest.raises(ValidationError, match="unknown source"):
        canonical_payload("paper", paper_payload(source="scraper"))
    assert canonical_payload("paper", paper_payload(source="pubmed"))["source"] == "pubmed"


def test_paper_allowed_use_is_explicit() -> None:
    with pytest.raises(ValidationError, match="unknown allowed_use"):
        canonical_payload("paper", paper_payload(allowed_use="free"))
    body = canonical_payload("paper", paper_payload(allowed_use="non_commercial"))
    assert body["allowed_use"] == "non_commercial"


def test_retracted_paper_records_when_it_was_checked() -> None:
    with pytest.raises(ValidationError, match="retraction_checked_at"):
        canonical_payload("paper", paper_payload(is_retracted=True))
    body = canonical_payload(
        "paper", paper_payload(is_retracted=True, retraction_checked_at="2026-11-27T00:00:00Z")
    )
    assert body["is_retracted"] is True


def test_paper_abstract_is_bounded() -> None:
    with pytest.raises(ValidationError, match="abstract is"):
        canonical_payload("paper", paper_payload(abstract="x" * 3001))


def test_claim_needs_a_quote() -> None:
    with pytest.raises(ValidationError, match="needs the quote"):
        canonical_payload("claim", claim_payload(quote=""))


def test_claim_offsets_must_be_a_pair() -> None:
    with pytest.raises(ValidationError, match="start, end"):
        canonical_payload("claim", claim_payload(quote_offsets=[1]))


def test_claim_offsets_must_be_forward() -> None:
    with pytest.raises(ValidationError, match="not a forward span"):
        canonical_payload("claim", claim_payload(quote_offsets=[5, 5]))


def test_claim_offsets_must_match_the_quote() -> None:
    with pytest.raises(ValidationError, match="the quote must be verbatim"):
        canonical_payload("claim", claim_payload(quote_offsets=[0, 3]))


def test_claim_offsets_are_integers() -> None:
    with pytest.raises(ValidationError, match="must be integers"):
        canonical_payload("claim", claim_payload(quote_offsets=[0.0, 37.0]))


def test_claim_quote_is_bounded() -> None:
    quote = "q" * (MAX_QUOTE_CHARS + 1)
    with pytest.raises(ValidationError, match="quote is"):
        canonical_payload("claim", claim_payload(quote=quote, quote_offsets=[0, len(quote)]))


def test_claim_carries_a_deterministic_token() -> None:
    first = canonical_payload("claim", claim_payload())
    second = canonical_payload("claim", claim_payload())
    assert first["citation_token"] == second["citation_token"]
    assert first["citation_token"].startswith("c")


def test_claim_token_identifies_the_span_not_the_text() -> None:
    quote = "ROCK inhibition raised phagocytosis"
    one = citation_token("p1", (10, 10 + len(quote)), quote)
    two = citation_token("p1", (11, 11 + len(quote)), quote)
    three = citation_token("p2", (10, 10 + len(quote)), quote)
    assert len({one, two, three}) == 3


def test_claim_token_is_recomputed_never_trusted() -> None:
    body = canonical_payload("claim", claim_payload(citation_token="forged"))
    assert body["citation_token"] != "forged"


def test_method_needs_the_paper_and_the_locator() -> None:
    with pytest.raises(ValidationError, match="paper_id"):
        canonical_payload("method", {"description": "d", "paper_id": "", "locator": "s1"})
    with pytest.raises(ValidationError, match="locator"):
        canonical_payload("method", {"description": "d", "paper_id": "p1", "locator": " "})


def test_hypothesis_status_is_known() -> None:
    with pytest.raises(ValidationError, match="unknown hypothesis status"):
        canonical_payload("hypothesis", {"text": "H", "status": "maybe"})


def test_blocked_hypothesis_needs_a_reason() -> None:
    with pytest.raises(ValidationError, match="blocked_reason"):
        canonical_payload("hypothesis", {"text": "H", "status": "blocked"})
    body = canonical_payload(
        "hypothesis", {"text": "H", "status": "blocked", "blocked_reason": "needs human"}
    )
    assert body["blocked_reason"] == "needs human"


def test_only_a_blocked_hypothesis_carries_a_reason() -> None:
    with pytest.raises(ValidationError, match="only a blocked hypothesis"):
        canonical_payload("hypothesis", {"text": "H", "status": "open", "blocked_reason": "stale"})


def test_hypothesis_version_is_positive() -> None:
    with pytest.raises(ValidationError, match="version"):
        canonical_payload("hypothesis", {"text": "H", "version": 0})


def test_payload_budget_refuses_bulk_data() -> None:
    authors = [f"Author number {index} of the consortium" for index in range(200)]
    with pytest.raises(ValidationError, match="budget"):
        canonical_payload("paper", paper_payload(authors=authors))


def test_a_full_quote_fits_the_budget() -> None:
    quote = "q" * MAX_QUOTE_CHARS
    body = canonical_payload("claim", claim_payload(quote=quote, quote_offsets=[0, len(quote)]))
    assert payload_size(body) <= MAX_PAYLOAD_BYTES


def test_canonical_payload_is_json_native() -> None:
    body = canonical_payload("claim", claim_payload())
    assert json.loads(json.dumps(body)) == body
    assert isinstance(body["quote_offsets"], list)


def test_corpus_entity_rejects_an_unknown_kind() -> None:
    with pytest.raises(ValidationError, match="unknown corpus entity kind"):
        CorpusEntity(
            id="1",
            kind="promotion",
            topic_id=None,
            session_id=None,
            created_at="now",
            payload={},
        )


def test_corpus_entity_rejects_an_oversized_payload() -> None:
    with pytest.raises(ValidationError, match="budget"):
        CorpusEntity(
            id="1",
            kind="hypothesis",
            topic_id=None,
            session_id=None,
            created_at="now",
            payload={"text": "x" * (MAX_PAYLOAD_BYTES + 1)},
        )


def test_claim_facets_are_stored_and_lowercased() -> None:
    body = canonical_payload(
        "claim",
        claim_payload(
            facets={
                "system": "mouse RPE",
                "direction": "INCREASE",
                "study_type": "In_Vivo",
                "outcome_class": "Tumor_Burden",
                "sample_size": "n=24",
            }
        ),
    )
    assert body["facets"] == {
        "system": "mouse RPE",
        "direction": "increase",
        "study_type": "in_vivo",
        "outcome_class": "tumor_burden",
        "sample_size": "n=24",
    }


def test_a_numeric_facet_value_is_refused_not_coerced() -> None:
    with pytest.raises(ValidationError, match="facet values must be strings"):
        canonical_payload("claim", claim_payload(facets={"sample_size": 3150}))


def test_unknown_facet_key_is_refused() -> None:
    with pytest.raises(ValidationError, match="unknown facet"):
        canonical_payload("claim", claim_payload(facets={"tissue": "RPE"}))


def test_facet_vocabularies_are_closed() -> None:
    with pytest.raises(ValidationError, match="unknown direction"):
        canonical_payload("claim", claim_payload(facets={"direction": "up"}))
    with pytest.raises(ValidationError, match="unknown study_type"):
        canonical_payload("claim", claim_payload(facets={"study_type": "wet_lab"}))
    with pytest.raises(ValidationError, match="unknown outcome_class"):
        canonical_payload("claim", claim_payload(facets={"outcome_class": "vibes"}))


def test_analysis_scope_is_closed_and_lowercased() -> None:
    body = canonical_payload("claim", claim_payload(facets={"analysis_scope": "Subgroup"}))
    assert body["facets"]["analysis_scope"] == "subgroup"
    with pytest.raises(ValidationError, match="unknown analysis_scope"):
        canonical_payload("claim", claim_payload(facets={"analysis_scope": "exploratory"}))


def test_timepoint_keeps_case_and_obeys_the_facet_limit() -> None:
    body = canonical_payload("claim", claim_payload(facets={"timepoint": "  Day 20  "}))
    assert body["facets"]["timepoint"] == "Day 20"
    canonical_payload("claim", claim_payload(facets={"timepoint": "x" * MAX_FACET_CHARS}))
    with pytest.raises(ValidationError, match="limit is 200"):
        canonical_payload("claim", claim_payload(facets={"timepoint": "x" * (MAX_FACET_CHARS + 1)}))


def test_legacy_claim_without_the_new_facets_is_valid() -> None:
    body = canonical_payload("claim", claim_payload(facets={"system": "mouse RPE"}))
    assert body["facets"] == {"system": "mouse RPE"}


def test_outcome_polarity_covers_every_class() -> None:
    assert set(OUTCOME_POLARITY) == set(OUTCOME_CLASSES)
    assert "unspecified" in ANALYSIS_SCOPES


def test_effect_of_folds_direction_by_polarity() -> None:
    assert effect_of({"direction": "increase", "outcome_class": "survival"}) == "better"
    assert effect_of({"direction": "decrease", "outcome_class": "survival"}) == "worse"
    assert effect_of({"direction": "decrease", "outcome_class": "adverse_event"}) == "better"
    assert effect_of({"direction": "increase", "outcome_class": "tumor_burden"}) == "worse"
    assert effect_of({"direction": "no_effect", "outcome_class": "insulin_homeostasis"}) == "none"
    assert effect_of({"direction": "increase", "outcome_class": "insulin_homeostasis"}) is None
    assert effect_of({"direction": "mixed", "outcome_class": "survival"}) is None


def test_identifier_urls_are_normalised_to_bare_values() -> None:
    assert normalize_identifier("pmid", "https://pubmed.ncbi.nlm.nih.gov/23903748") == "23903748"
    assert normalize_identifier("pmid", "https://pubmed.ncbi.nlm.nih.gov/23903748/") == "23903748"
    assert (
        normalize_identifier("pmcid", "https://www.ncbi.nlm.nih.gov/pmc/articles/4221854")
        == "PMC4221854"
    )
    assert normalize_identifier("pmcid", "https://europepmc.org/articles/PMC42") == "PMC42"


def test_paper_accepts_an_arxiv_identifier() -> None:
    body = canonical_payload(
        "paper",
        paper_payload(
            doi=None,
            pmid=None,
            pmcid=None,
            openalex_id=None,
            arxiv_id="arXiv:2101.00001v2",
            source="arxiv",
        ),
    )
    assert body["arxiv_id"] == "2101.00001"
    assert body["source"] == "arxiv"


def test_paper_identity_falls_back_to_arxiv() -> None:
    body = canonical_payload(
        "paper",
        paper_payload(doi=None, pmid=None, pmcid=None, openalex_id=None, arxiv_id="2101.00001"),
    )
    assert identity_key("paper", body) == "paper:arxiv:2101.00001"


def test_artifact_map_requires_an_artifact() -> None:
    with pytest.raises(ValidationError, match="needs artifact_sha256"):
        canonical_payload("paper", paper_payload(artifact_map_sha256="a" * 64))


def test_artifact_map_digest_is_validated_and_lowercased() -> None:
    body = canonical_payload(
        "paper",
        paper_payload(artifact_sha256="b" * 64, artifact_map_sha256="A" * 64),
    )
    assert body["artifact_map_sha256"] == "a" * 64

    with pytest.raises(ValidationError, match="artifact_map_sha256"):
        canonical_payload(
            "paper",
            paper_payload(artifact_sha256="b" * 64, artifact_map_sha256="short"),
        )


def test_entity_name_normalization_keeps_internal_punctuation() -> None:
    assert normalize_entity_name("  TP53  ") == "tp53"
    assert normalize_entity_name("IL-6") != normalize_entity_name("IL6")
    assert normalize_entity_name("β-catenin") == normalize_entity_name("β-CATENIN")


def test_curie_normalization_uppercases_the_prefix_only() -> None:
    assert normalize_curie("hgnc:11998") == "HGNC:11998"
    assert normalize_curie("https://identifiers.org/HGNC:11998") == "HGNC:11998"
    assert normalize_curie("HGNC:HGNC:11998") == "HGNC:11998"
    with pytest.raises(ValidationError, match="curie"):
        normalize_curie("not-a-curie")


def test_entity_payload_dedupes_aliases_and_drops_the_label() -> None:
    body = canonical_payload(
        "entity",
        {"type": "gene", "label": "TP53", "aliases": ["p53", "P53", " TP53 "]},
    )
    assert body["aliases"] == ["p53"]
    assert body["source"] == "manual"


def test_entity_payload_requires_a_known_type_and_a_label() -> None:
    with pytest.raises(ValidationError, match="unknown entity type"):
        canonical_payload("entity", {"type": "starship", "label": "X"})
    with pytest.raises(ValidationError, match="label"):
        canonical_payload("entity", {"type": "gene", "label": "   "})


def test_entity_payload_refuses_more_than_sixteen_aliases() -> None:
    aliases = [f"alias-{index}" for index in range(MAX_ENTITY_ALIASES + 1)]
    with pytest.raises(ValidationError, match="aliases"):
        canonical_payload("entity", {"type": "gene", "label": "X", "aliases": aliases})


def test_entity_identity_is_the_curie_only() -> None:
    assert identity_key("entity", {"type": "gene", "curie": "HGNC:11998"}) == (
        "entity:gene:HGNC:11998"
    )
    assert identity_key("entity", {"type": "gene", "label": "TP53"}) is None


def test_canonical_entity_names_are_normalized_and_ordered() -> None:
    body = canonical_payload(
        "entity", {"type": "gene", "label": "TP53", "aliases": ["p53", "TRP53"]}
    )
    assert canonical_entity_names(body) == ("tp53", "p53", "trp53")


def test_entity_payload_preserves_label_and_alias_spelling() -> None:
    body = canonical_payload(
        "entity",
        {"type": "gene", "label": "TP53", "aliases": ["p53", "P53", "TRP53"]},
    )
    assert body["label"] == "TP53"
    assert body["aliases"] == ["p53", "TRP53"]
    assert canonical_entity_names(body) == ("tp53", "p53", "trp53")


def test_entity_identity_casefolds_the_type() -> None:
    assert identity_key("entity", {"type": "GENE", "curie": "hgnc:11998"}) == (
        "entity:gene:HGNC:11998"
    )


def test_entity_identity_needs_a_string_type() -> None:
    assert identity_key("entity", {"type": 7, "curie": "HGNC:1"}) is None


def test_entity_license_must_be_a_string() -> None:
    with pytest.raises(ValidationError, match="license"):
        canonical_payload("entity", {"type": "gene", "label": "X", "license": 0})


def test_local_identifier_is_an_identity_of_last_resort() -> None:
    from dataclasses import asdict

    from lise.models import Paper, canonical_identifiers

    paper = Paper(
        title="Synthetic",
        authors=("A",),
        year=2024,
        local_id="LOCAL:Case-1",
        source="local_file",
        artifact_sha256="a" * 64,
    )
    payload = canonical_payload("paper", asdict(paper))
    assert payload["local_id"] == "case-1"
    assert canonical_identifiers(payload) == {"local": "case-1"}
    assert identity_key("paper", payload) == "paper:local:case-1"


def test_a_doi_still_wins_over_a_local_id() -> None:
    payload = canonical_payload(
        "paper",
        {"title": "T", "authors": ["A"], "year": 2024, "doi": "10.1/x", "local_id": "case-1"},
    )
    assert identity_key("paper", payload) == "paper:doi:10.1/x"


def test_a_local_id_must_be_a_slug() -> None:
    with pytest.raises(ValidationError):
        canonical_payload(
            "paper",
            {
                "title": "T",
                "authors": ["A"],
                "year": 2024,
                "local_id": "has space",
                "artifact_sha256": "a" * 64,
            },
        )
    with pytest.raises(ValidationError):
        canonical_payload(
            "paper",
            {
                "title": "T",
                "authors": ["A"],
                "year": 2024,
                "local_id": "-leading-dash",
                "artifact_sha256": "a" * 64,
            },
        )


def test_a_paper_without_any_identifier_is_still_refused() -> None:
    with pytest.raises(ValidationError):
        canonical_payload("paper", {"title": "T", "authors": ["A"], "year": 2024})


def test_a_local_paper_needs_its_text_digest() -> None:
    with pytest.raises(ValidationError, match="must declare the artifact digest"):
        canonical_payload(
            "paper", {"title": "T", "authors": ["A"], "year": 2024, "local_id": "case-1"}
        )
    body = canonical_payload(
        "paper",
        {
            "title": "T",
            "authors": ["A"],
            "year": 2024,
            "local_id": "case-1",
            "artifact_sha256": "a" * 64,
        },
    )
    assert body["local_id"] == "case-1"
    external = canonical_payload(
        "paper",
        {"title": "T", "authors": ["A"], "year": 2024, "doi": "10.1/x", "local_id": "case-1"},
    )
    assert external["doi"] == "10.1/x"


def test_local_slug_pattern_is_shared_and_named() -> None:
    from lise.models import LOCAL_ID_PATTERN

    assert LOCAL_ID_PATTERN.fullmatch("case-1")
    assert LOCAL_ID_PATTERN.fullmatch("has space") is None
    with pytest.raises(ValidationError, match="a-z0-9"):
        canonical_payload(
            "paper",
            {
                "title": "T",
                "authors": ["A"],
                "year": 2024,
                "local_id": "has space",
                "artifact_sha256": "a" * 64,
            },
        )


def test_effect_of_knows_the_insulin_split() -> None:
    assert effect_of({"direction": "increase", "outcome_class": "insulin_sensitivity"}) == "better"
    assert effect_of({"direction": "decrease", "outcome_class": "insulin_sensitivity"}) == "worse"
    assert effect_of({"direction": "increase", "outcome_class": "insulin_resistance"}) == "worse"
    assert effect_of({"direction": "increase", "outcome_class": "insulin_level"}) == "worse"

"""Tests for the match form: plural folding without touching identity."""

from __future__ import annotations

import pytest

from lise.lexicon import synonyms
from lise.matching import MIN_MENTION_NAME_CHARS, CorpusNames, NameIndex, match_form
from lise.models import ValidationError


def test_case_and_spacing_fold_like_identity() -> None:
    assert match_form("  Ketogenic   Diet ") == "ketogenic diet"


def test_plural_and_singular_meet_in_the_middle() -> None:
    assert match_form("ketogenic diets") == match_form("ketogenic diet")
    assert match_form("standard diets") == match_form("standard diet")
    assert match_form("tumours") == match_form("tumour")


def test_plural_folding_leaves_ambiguous_endings_alone() -> None:
    assert match_form("analysis") == "analysis"
    assert match_form("status") == "status"
    assert match_form("metastases") == "metastases"
    assert match_form("doses") == "doses"
    assert match_form("glucose") == "glucose"
    assert match_form("analyses") == "analyses"
    assert match_form("species") == "species"
    assert match_form("series") == "series"


def test_hyphen_and_short_words_are_not_folded_into_new_names() -> None:
    assert match_form("SD-UR") == "sd-ur"
    assert match_form("KD") == "kd"
    assert match_form("IL-6") == "il-6"


def test_ies_becomes_y_only_for_real_plurals() -> None:
    assert match_form("therapies") == "therapy"


def test_empty_name_is_refused() -> None:
    with pytest.raises(ValidationError):
        match_form("   ")


def test_the_index_prefers_the_longest_name_at_a_position() -> None:
    index = NameIndex([("protein", "IL-6", "a"), ("protein", "IL-6R", "b"), ("gene", "TP53", "c")])
    assert [name for _, _, name, _ in index.matches("IL-6R binds IL-6")] == ["il-6r", "il-6"]
    assert index.matches("TP53 stays TP53")[0][2] == "tp53"


def test_the_index_does_not_glue_a_nested_name_inside_a_longer_token() -> None:
    index = NameIndex([("gene", "il-6", "a"), ("gene", "il-6b", "b")])
    assert index.matches("il-6b levels") == [(0, 5, "il-6b", (("gene", "b"),))]
    assert index.names_in("il-6b levels") == {"il-6b": frozenset({"b"})}
    assert index.matches("il-6 levels") == [(0, 4, "il-6", (("gene", "a"),))]
    assert index.names_in("il-6 levels") == {"il-6": frozenset({"a"})}


def test_names_in_keeps_every_nested_name_the_value_names() -> None:
    index = NameIndex([("phenotype", "tumour", "a"), ("phenotype", "tumour growth", "b")])
    assert index.names_in("tumour growth") == {
        "tumour": frozenset({"a"}),
        "tumour growth": frozenset({"b"}),
    }


def test_a_name_owned_by_two_nodes_reports_both_owners() -> None:
    index = NameIndex([("gene", "TP53", "a"), ("disease", "TP53", "b")])
    assert index.names_in("TP53 is discussed") == {"tp53": frozenset({"a", "b"})}
    assert index.owners_of("TP53") == frozenset({"a", "b"})


def test_the_minimum_length_belongs_to_the_mention_caller() -> None:
    short = NameIndex([("chemical", "KD", "a")], min_chars=MIN_MENTION_NAME_CHARS)
    assert len(short) == 0
    assert short.matches("KD diet") == []
    full = NameIndex([("chemical", "KD", "a")])
    assert full.owners_of("KD") == frozenset({"a"})


def test_owners_of_is_an_exact_name_lookup_not_a_scan() -> None:
    index = NameIndex([("concept", "standard diet", "a")])
    assert index.owners_of("standard diets") == frozenset({"a"})
    assert index.owners_of("standard diet plus exercise") == frozenset()
    assert index.names_in("standard diet plus exercise") == {"standard diet": frozenset({"a"})}


def test_empty_text_names_nothing() -> None:
    index = NameIndex([("concept", "standard diet", "a")])
    assert index.matches("   ") == []
    assert index.names_in("   ") == {}
    assert index.owners_of("   ") == frozenset()


def test_corpus_names_memoises_one_index_per_min_chars() -> None:
    names = (("gene", "TP53", "n1"), ("gene", "p53", "n1"))
    snapshot = CorpusNames(epoch=4, names=names, synonyms=synonyms(names))

    assert snapshot.epoch == 4
    assert snapshot.names == names
    assert snapshot.index() is snapshot.index()
    assert snapshot.index(min_chars=MIN_MENTION_NAME_CHARS) is snapshot.index(
        min_chars=MIN_MENTION_NAME_CHARS
    )
    assert snapshot.index(min_chars=MIN_MENTION_NAME_CHARS) is not snapshot.index()
    assert snapshot.index(min_chars=3).owners_of("p53") == frozenset({"n1"})
    assert snapshot.index(min_chars=3).owners_of("kd") == frozenset()


def test_corpus_names_is_immutable_and_carries_the_fresh_synonyms() -> None:
    names = (("gene", "TP53", "n1"), ("gene", "p53", "n1"))
    snapshot = CorpusNames(epoch=1, names=names, synonyms=synonyms(names))

    assert snapshot.synonyms == synonyms(list(names))
    assert snapshot.synonyms["tp53"] == frozenset({"p53", "TP53"})
    with pytest.raises((AttributeError, TypeError)):
        snapshot.epoch = 2  # type: ignore[misc]
    with pytest.raises(TypeError):
        snapshot.synonyms["x"] = frozenset({"y"})  # type: ignore[index]

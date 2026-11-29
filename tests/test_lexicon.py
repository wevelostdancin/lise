"""Tests for the abbreviation lexicon: folding, phrases and query extras."""

from __future__ import annotations

from lise.lexicon import fold, phrase, query_extras, synonyms


def test_fold_transliterates_greek_and_folds_case_and_spaces() -> None:
    assert fold("β-Hydroxybutyrate") == "beta hydroxybutyrate"
    assert fold("  HDL / cholesterol  ") == "hdl cholesterol"
    assert fold("T2DM") == "t2dm"


def test_phrase_tokenizes_the_way_the_index_does() -> None:
    assert phrase("HDL-cholesterol") == '"hdl cholesterol"'
    assert phrase("βHB") == '"βhb"'


def test_synonyms_group_names_by_node() -> None:
    names = [
        ("concept", "hdl-cholesterol", "node-1"),
        ("concept", "high-density lipoprotein", "node-1"),
        ("concept", "oxct1", "node-2"),
    ]

    known = synonyms(names)

    assert known["hdl cholesterol"] == frozenset({"hdl-cholesterol", "high-density lipoprotein"})
    assert "oxct1" not in known


def test_synonyms_drop_a_name_that_two_nodes_share() -> None:
    names = [("concept", "kd", "diet"), ("disease", "kd", "disease")]

    assert synonyms(names) == {}


def test_query_extras_adds_sibling_phrases_and_greek_counterparts() -> None:
    known = {
        "hdl cholesterol": frozenset({"hdl-cholesterol", "high-density lipoprotein"}),
        "high density lipoprotein": frozenset({"hdl-cholesterol", "high-density lipoprotein"}),
        "beta hydroxybutyrate": frozenset({"β-hydroxybutyrate", "βhb"}),
    }

    extras = query_extras("high-density lipoprotein and beta-hydroxybutyrate", known)

    assert '"hdl cholesterol"' in extras
    assert '"βhb"' in extras
    assert '"β"' in extras


def test_query_extras_ignores_unknown_names() -> None:
    assert query_extras("nothing here", {}) == []

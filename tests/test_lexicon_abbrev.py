"""In-article abbreviations: the authors' own long forms, located deterministically."""

from __future__ import annotations

from lise.lexicon import expand_abbreviations, extract_local_abbreviations


def test_parenthetical_definition_is_found_with_offsets() -> None:
    text = "Mice received a ketogenic diet (KD) for three weeks."
    found = extract_local_abbreviations(text)
    assert "KD" in found
    definition = found["KD"]
    assert definition.short == "KD"
    assert definition.long == "ketogenic diet"
    start, end = definition.offsets
    assert text[start:end] == "ketogenic diet (KD)"


def test_hyphenated_short_form_and_comma_in_long_form() -> None:
    text = "Animals ate standard rodent diet, unrestricted (SD-UR) or chow."
    found = extract_local_abbreviations(text)
    assert found["SD-UR"].long == "standard rodent diet, unrestricted"
    assert text[found["SD-UR"].offsets[0] : found["SD-UR"].offsets[1]] == (
        "standard rodent diet, unrestricted (SD-UR)"
    )


def test_mixed_case_short_form() -> None:
    text = "Cyclic GMP-AMP synthase (cGAS) senses cytosolic DNA."
    found = extract_local_abbreviations(text)
    assert found["cGAS"].long == "Cyclic GMP-AMP synthase"


def test_non_definitions_are_not_abbreviations() -> None:
    text = "As shown (Figure 2) and (p<0.05), the effect was small (n=12)."
    assert extract_local_abbreviations(text) == {}


def test_expansion_is_token_aware() -> None:
    text = "A ketogenic diet (KD) was compared with a standard diet (SD)."
    abbreviations = extract_local_abbreviations(text)
    assert expand_abbreviations("KD vs SD", abbreviations) == "ketogenic diet vs standard diet"
    assert expand_abbreviations("KDA vs SD", abbreviations) == "KDA vs standard diet"
    assert expand_abbreviations("KD vs chow", abbreviations) == "ketogenic diet vs chow"

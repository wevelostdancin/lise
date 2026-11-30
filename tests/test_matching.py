"""Tests for the match form: plural folding without touching identity."""

from __future__ import annotations

import pytest

from lise.matching import match_form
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

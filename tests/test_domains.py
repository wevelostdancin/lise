"""Domain packs: the biomedical profile mirrors the historical constants."""

from __future__ import annotations

import pytest

from lise import models
from lise.domains import DEFAULT_DOMAIN, get_domain_pack, list_domain_packs


def test_biomed_mirrors_the_closed_biomedical_vocabulary() -> None:
    pack = get_domain_pack()
    assert pack.id == "biomed"
    assert pack.study_types == models.STUDY_TYPES
    assert pack.outcome_classes == models.OUTCOME_CLASSES
    assert dict(pack.outcome_polarity) == dict(models.OUTCOME_POLARITY)
    assert set(pack.outcome_keywords) <= pack.outcome_classes
    assert "dosage" in pack.comparison_axes


def test_every_pack_is_closed_and_internally_consistent() -> None:
    for domain_id in list_domain_packs():
        pack = get_domain_pack(domain_id)
        assert pack.id == domain_id
        assert pack.study_types
        assert pack.outcome_classes
        assert pack.comparison_axes
        assert set(pack.outcome_polarity) <= pack.outcome_classes
        assert set(pack.outcome_keywords) <= pack.outcome_classes
        for values in pack.outcome_keywords.values():
            assert isinstance(values, tuple)


def test_default_pack_is_listed_first() -> None:
    packs = list_domain_packs()
    assert packs[0] == DEFAULT_DOMAIN
    assert len(set(packs)) == len(packs)


def test_unknown_domain_is_refused() -> None:
    with pytest.raises(ValueError):
        get_domain_pack("astrology")


def test_packs_do_not_share_outcome_classes() -> None:
    molecular = get_domain_pack("molecular_biology")
    chemistry = get_domain_pack("chemistry_materials")
    assert molecular.outcome_classes != chemistry.outcome_classes
    assert "other" not in molecular.outcome_classes

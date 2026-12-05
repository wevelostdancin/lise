"""Pluggable disciplinary profiles for the epistemic core.

The core vocabulary (study types, outcome classes, how an outcome moves) is
closed on purpose: a free-text vocabulary makes two wordings of one endpoint
incomparable.  It is also discipline-specific, so it lives in JSON profiles
instead of module constants: the biomedical profile is the default and mirrors
the historical constants exactly, and other fields bring their own closed lists.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

__all__ = [
    "DEFAULT_DOMAIN",
    "DomainPack",
    "get_domain_pack",
    "list_domain_packs",
]

DEFAULT_DOMAIN = "biomed"

#: Where the profiles live; one JSON file per discipline.
PACK_DIR = Path(__file__).resolve().parent / "data" / "domains"

_REQUIRED_KEYS = frozenset(
    {
        "id",
        "version",
        "study_types",
        "outcome_classes",
        "outcome_polarity",
        "outcome_keywords",
        "comparison_axes",
    }
)


@dataclass(frozen=True)
class DomainPack:
    """One discipline: what counts as a study, an outcome and a comparison axis."""

    id: str
    version: str
    study_types: frozenset[str]
    outcome_classes: frozenset[str]
    outcome_polarity: Mapping[str, str]
    outcome_keywords: Mapping[str, tuple[str, ...]]
    comparison_axes: tuple[str, ...]
    extraction_guidance: str = ""


def _string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def _strings(value: Any, label: str) -> frozenset[str]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{label} must be a non-empty list")
    items = {_string(item, f"{label}[]") for item in value}
    if len(items) != len(value):
        raise ValueError(f"{label} has duplicates")
    return frozenset(items)


def _pack_from_json(data: Mapping[str, Any], path: Path) -> DomainPack:
    unknown = sorted(set(data) - _REQUIRED_KEYS - {"extraction_guidance"})
    if unknown:
        raise ValueError(f"{path.name}: unknown pack key {unknown[0]!r}")
    missing = sorted(_REQUIRED_KEYS - set(data))
    if missing:
        raise ValueError(f"{path.name}: missing pack key {missing[0]!r}")
    study_types = _strings(data["study_types"], f"{path.name}.study_types")
    outcome_classes = _strings(data["outcome_classes"], f"{path.name}.outcome_classes")
    polarity_raw = data["outcome_polarity"]
    if not isinstance(polarity_raw, Mapping):
        raise ValueError(f"{path.name}.outcome_polarity must be an object")
    polarity = {
        str(key): _string(value, f"{path.name}.outcome_polarity")
        for key, value in polarity_raw.items()
    }
    unknown_classes = sorted(set(polarity) - outcome_classes)
    if unknown_classes:
        raise ValueError(f"{path.name}: polarity names unknown class {unknown_classes[0]!r}")
    allowed = {"higher_better", "higher_worse", "axis"}
    bad_polarity = sorted({value for value in polarity.values() if value not in allowed})
    if bad_polarity:
        raise ValueError(f"{path.name}: unknown polarity {bad_polarity[0]!r}")
    keywords_raw = data["outcome_keywords"]
    if not isinstance(keywords_raw, Mapping):
        raise ValueError(f"{path.name}.outcome_keywords must be an object")
    keywords: dict[str, tuple[str, ...]] = {}
    for key, values in keywords_raw.items():
        if key not in outcome_classes:
            raise ValueError(f"{path.name}: keywords name unknown class {key!r}")
        if not isinstance(values, list):
            raise ValueError(f"{path.name}.outcome_keywords[{key!r}] must be a list")
        keywords[str(key)] = tuple(
            _string(item, f"{path.name}.outcome_keywords[{key!r}][]") for item in values
        )
    return DomainPack(
        id=_string(data["id"], f"{path.name}.id"),
        version=str(data["version"]),
        study_types=study_types,
        outcome_classes=outcome_classes,
        outcome_polarity=polarity,
        outcome_keywords=keywords,
        comparison_axes=tuple(
            _string(item, f"{path.name}.comparison_axes[]") for item in data["comparison_axes"]
        ),
        extraction_guidance=str(data.get("extraction_guidance") or ""),
    )


@lru_cache(maxsize=1)
def _packs() -> dict[str, DomainPack]:
    packs: dict[str, DomainPack] = {}
    for path in sorted(PACK_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, Mapping):
            raise ValueError(f"{path.name}: a pack must be a JSON object")
        pack = _pack_from_json(data, path)
        if pack.id in packs:
            raise ValueError(f"duplicate domain pack id {pack.id!r}")
        packs[pack.id] = pack
    if DEFAULT_DOMAIN not in packs:
        raise ValueError(f"the default domain pack {DEFAULT_DOMAIN!r} is missing")
    return packs


def get_domain_pack(domain_id: str = DEFAULT_DOMAIN) -> DomainPack:
    """Return a loaded pack; an unknown discipline is a refusal, not a fallback."""
    try:
        return _packs()[domain_id]
    except KeyError as exc:
        raise ValueError(
            f"unknown domain pack {domain_id!r}: expected one of {sorted(_packs())}"
        ) from exc


def list_domain_packs() -> tuple[str, ...]:
    """Every available pack id, the default first."""
    ids = sorted(_packs())
    return tuple([DEFAULT_DOMAIN] + [item for item in ids if item != DEFAULT_DOMAIN])

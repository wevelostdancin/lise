"""The curated condition vocabulary, loaded into a corpus as entities.

A facet value is free text, and the same condition is spelled many ways:
"standard diet", "standard diet (SD)", "SD-UR", "normal diet", "standard rodent
chow".  Unless an entity stands behind those spellings every comparison calls
them different experiments, and both the conflict scan and the novelty cluster
fall back to string equality.  This module carries the curated vocabulary as
data (`data/conditions.json`) and attaches it to a corpus through the same
`service.attach_entity` seam, so an existing node is enriched with aliases
rather than duplicated and the run is idempotent.

The vocabulary is data, not a model guess: every alias occurs in the conflict
corpus, and a wrong merge is a wrong identity in every later verdict, so the
list stays short and is reviewed as an artifact.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources
from typing import Any

from lise.kernel import LiseStore
from lise.matching import match_form
from lise.models import EntityNode, ValidationError
from lise.service import attach_entity

__all__ = ["CONDITION_VOCABULARY_PATH", "ConditionEntry", "condition_vocabulary", "seed_conditions"]

#: Where the curated data lives inside the package.
CONDITION_VOCABULARY_PATH = "data/conditions.json"

#: The only vocabulary version this module understands.
_VOCABULARY_VERSION = 1

#: Who curated the entries; stored on the node so a later reader can weigh it.
_SOURCE = "condition-vocabulary"


@dataclass(frozen=True)
class ConditionEntry:
    """One condition, its entity type, its aliases and why it is here."""

    label: str
    entity_type: str
    aliases: tuple[str, ...]
    note: str = ""


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"condition vocabulary: {field} must be a non-empty string")
    return value.strip()


def _entry(raw: object, index: int) -> ConditionEntry:
    if not isinstance(raw, dict):
        raise ValidationError(f"condition vocabulary: entry {index} must be an object")
    aliases = raw.get("aliases")
    if not isinstance(aliases, list):
        raise ValidationError(f"condition vocabulary: entry {index} aliases must be a list")
    note = raw.get("note", "")
    if not isinstance(note, str):
        raise ValidationError(f"condition vocabulary: entry {index} note must be a string")
    return ConditionEntry(
        label=_text(raw.get("label"), f"entry {index} label"),
        entity_type=_text(raw.get("type"), f"entry {index} type").casefold(),
        aliases=tuple(_text(alias, f"entry {index} alias") for alias in aliases),
        note=note,
    )


def _reject_shared_spellings(entries: tuple[ConditionEntry, ...]) -> None:
    """One spelling may name one condition; two entries sharing it would merge.

    The matcher folds case and number, so a collision is checked on the folded
    form: "Standard Diets" in two entries is the same collision as "standard
    diet".  A wrong merge here is a wrong identity in every later verdict.
    """
    owners: dict[str, str] = {}
    for entry in entries:
        for name in (entry.label, *entry.aliases):
            form = match_form(name)
            owner = owners.get(form)
            if owner is not None and owner != entry.label:
                raise ValidationError(
                    f"condition vocabulary: {name!r} names both {owner!r} and {entry.label!r}"
                )
            owners[form] = entry.label


def condition_vocabulary() -> tuple[ConditionEntry, ...]:
    """Load and validate the curated vocabulary; no store is touched."""
    try:
        raw = (
            resources.files("lise").joinpath(CONDITION_VOCABULARY_PATH).read_text(encoding="utf-8")
        )
    except OSError as exc:
        raise ValidationError(f"condition vocabulary: cannot read the artifact: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"condition vocabulary: malformed JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValidationError("condition vocabulary: the artifact must be an object")
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version != _VOCABULARY_VERSION:
        raise ValidationError(
            f"condition vocabulary: version must be {_VOCABULARY_VERSION}, got {version!r}"
        )
    entries = data.get("conditions")
    if not isinstance(entries, list) or not entries:
        raise ValidationError("condition vocabulary: conditions must be a non-empty list")
    parsed = tuple(_entry(raw_entry, index) for index, raw_entry in enumerate(entries))
    _reject_shared_spellings(parsed)
    return parsed


def seed_conditions(
    store: LiseStore,
    *,
    session_id: str,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Attach the curated vocabulary to a corpus and report what happened.

    An entry whose label or alias already names a node merges into it: the node
    keeps its provenance and gains the new alias.  A missing condition becomes a
    new node.  Running the function twice writes nothing the second time, which
    is what makes it usable in a corpus bootstrap.
    """
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValidationError("seed_conditions needs a non-empty session_id")
    corpus = store.corpus()
    before = corpus.count(kind="entity")
    rows: list[dict[str, Any]] = []
    for entry in condition_vocabulary():
        entity_id, method = attach_entity(
            store,
            EntityNode(
                type=entry.entity_type,
                label=entry.label,
                aliases=entry.aliases,
                source=_SOURCE,
                license="Apache-2.0",
            ),
            session_id=session_id,
            audit=f"condition vocabulary: {entry.label}",
            run_id=run_id,
        )
        rows.append({"label": entry.label, "entity_id": entity_id, "method": method})
    after = corpus.count(kind="entity")
    return {
        "conditions": len(rows),
        "new_entities": after - before,
        "entities": rows,
    }

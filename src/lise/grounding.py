"""Ground a corpus entity in an external ontology.

The corpus name index decides what a text mentions; an ontology decides what
the entity *is*. A CURIE is accepted only when the ontology artifact has an
exact (folded) match for one of the entity's names and exactly one ontology
term fits that name: a guess here would merge two subjects across papers, which
is the one thing the evidence graph must not do.

The artifact is a cache of an external curated ontology (EBI OLS, MeSH, MONDO,
ChEBI), never a hand-written dictionary; every term carries its ontology, CURIE,
label and lookup URL, and the build script records the licence.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from lise.lexicon import fold
from lise.models import ValidationError

__all__ = ["OntologyTerm", "load_terms", "propose"]

#: A CURIE is PREFIX:LOCAL; anything else is a broken ontology row.
_CURIE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*:[A-Za-z0-9_.-]+")


@dataclass(frozen=True)
class OntologyTerm:
    """One ontology entry: the name it was found under and where it lives."""

    name: str
    curie: str
    label: str
    ontology: str
    url: str = ""


def load_terms(path: str | Path) -> dict[str, OntologyTerm]:
    """Read a grounding artifact into a folded-name to term map.

    Two different CURIEs for one folded name are a human question, so the name
    is dropped: proposal must never pick one of them silently.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValidationError(f"ontology artifact {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValidationError(f"ontology artifact {path} is not JSON: {exc}") from exc
    if not isinstance(data, Mapping) or not isinstance(data.get("terms"), list):
        raise ValidationError("ontology artifact needs a 'terms' list")
    terms: dict[str, OntologyTerm] = {}
    disputed: set[str] = set()
    for row in data["terms"]:
        if not isinstance(row, Mapping):
            raise ValidationError("ontology term must be an object")
        name = str(row.get("name") or "").strip()
        curie = str(row.get("curie") or "").strip()
        if not name or _CURIE.fullmatch(curie) is None:
            continue
        key = fold(name)
        term = OntologyTerm(
            name=name,
            curie=curie,
            label=str(row.get("label") or name),
            ontology=str(row.get("ontology") or ""),
            url=str(row.get("url") or ""),
        )
        existing = terms.get(key)
        if existing is not None and existing.curie != term.curie:
            disputed.add(key)
        terms[key] = term
    for key in disputed:
        terms.pop(key, None)
    return terms


def propose(
    names: Sequence[str], terms: Mapping[str, OntologyTerm]
) -> tuple[OntologyTerm | None, str]:
    """The single ontology term the names agree on, or a reason there is none.

    Status is "matched", "unmatched" (nothing known) or "ambiguous" (the names
    point at different terms, so the caller must not choose).
    """
    found: dict[str, OntologyTerm] = {}
    for name in names:
        cleaned = str(name or "").strip()
        if not cleaned:
            continue
        term = terms.get(fold(cleaned))
        if term is not None:
            found.setdefault(term.curie, term)
    if len(found) == 1:
        return next(iter(found.values())), "matched"
    return None, ("ambiguous" if found else "unmatched")

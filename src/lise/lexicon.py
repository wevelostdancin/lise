"""The corpus reads its own abbreviations.

A paper defines "high-density lipoprotein (HDL)" once and then says HDL for the
rest of its life; a question may use either form. The lexicon is not a
dictionary: it is the name index the corpus already has. A query that contains
one of an entity's names is expanded with that entity's other names, and the
Greek letters of a query get their Latin spelling, so "beta-hydroxybutyrate"
can reach a claim that only says "βHB".

Expansion is a search convenience, never a fact: it changes which claims are
returned, not what the corpus claims.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping

__all__ = ["fold", "phrase", "query_extras", "synonyms"]

_TOKENS = re.compile(r"[^\W_]+", re.UNICODE)

#: Greek letters that name a compound in biomedical text.
_GREEK: dict[str, str] = {
    "α": "alpha",
    "β": "beta",
    "γ": "gamma",
    "δ": "delta",
    "κ": "kappa",
    "λ": "lambda",
    "µ": "mu",
    "μ": "mu",
    "σ": "sigma",
    "τ": "tau",
    "φ": "phi",
    "χ": "chi",
    "ω": "omega",
}

#: Both directions, so a query in either spelling reaches the other.
_GREEK_NAMES: dict[str, tuple[str, ...]] = {}
for _letter, _name in _GREEK.items():
    _GREEK_NAMES[_name] = (*_GREEK_NAMES.get(_name, ()), _letter)
    _GREEK_NAMES[_letter] = (*_GREEK_NAMES.get(_letter, ()), _name)


def fold(text: str) -> str:
    """Fold a name or a query for matching: Greek to Latin, case and spaces gone."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    folded = "".join(_GREEK.get(char, char) for char in folded)
    return " ".join("".join(char if char.isalnum() else " " for char in folded).split())


def phrase(name: str) -> str:
    """A quoted FTS5 phrase for one name, tokenized the way the index is."""
    tokens = _TOKENS.findall(unicodedata.normalize("NFKC", name).casefold())
    return '"' + " ".join(tokens) + '"'


def synonyms(names: Iterable[tuple[str, str, str]]) -> dict[str, frozenset[str]]:
    """Map every folded name to the other names of the same node.

    A folded name that two nodes share is dropped: expanding it would guess which
    entity the query meant, and a wrong synonym is worse than no synonym.
    """
    by_node: dict[str, list[str]] = {}
    for _, name, node_id in names:
        by_node.setdefault(node_id, []).append(name)
    owners: dict[str, set[str]] = {}
    values: dict[str, list[str]] = {}
    for node_id, node_names in by_node.items():
        for name in node_names:
            key = fold(name)
            if not key:
                continue
            owners.setdefault(key, set()).add(node_id)
            values[key] = node_names
    return {
        key: frozenset(values[key])
        for key, node_ids in owners.items()
        if len(node_ids) == 1 and len(set(values[key])) > 1
    }


def query_extras(query: str, known: Mapping[str, frozenset[str]]) -> list[str]:
    """Extra FTS5 terms for a query: sibling names and Greek/Latin counterparts.

    A name is matched as a whole phrase inside the query, longest first, so
    "high-density lipoprotein" wins over "lipoprotein" alone.
    """
    padded = f" {fold(query)} "
    extras: list[str] = []
    for name in sorted(known, key=len, reverse=True):
        if name and f" {name} " in padded:
            extras.extend(phrase(other) for other in sorted(known[name]))
    for token in _TOKENS.findall(unicodedata.normalize("NFKC", query).casefold()):
        extras.extend(f'"{other}"' for other in _GREEK_NAMES.get(token, ()))
    return list(dict.fromkeys(extras))

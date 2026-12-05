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
from dataclasses import dataclass

__all__ = [
    "LocalAbbreviation",
    "expand_abbreviations",
    "extract_local_abbreviations",
    "fold",
    "phrase",
    "query_extras",
    "synonyms",
]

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


#: One in-article definition: the authors' long form and the short form they use.
@dataclass(frozen=True)
class LocalAbbreviation:
    """A short form defined inside one article, with the span it was defined at."""

    short: str
    long: str
    #: Character span of the definition ("long form (SHORT)") in the article text.
    offsets: tuple[int, int]


#: Candidates inside parentheses: letters/digits/hyphen/plus/dot, 2-12 chars.
_SHORT_FORM = re.compile(r"\(([A-Za-z][A-Za-z0-9+.\-]{1,11})\)")

#: A long form is a window before the parenthesis; longer candidates are noise.
_LONG_FORM_WINDOW = 160


def _is_short_form(candidate: str) -> bool:
    if len(candidate) < 2 or len(candidate) > 12:
        return False
    if not any(ch.isalpha() for ch in candidate):
        return False
    if sum(ch.isalpha() for ch in candidate) < 2:
        return False
    return not candidate.islower() or len(candidate) <= 3


def _match_long_form(text: str, open_paren: int, short: str) -> int | None:
    """Scan backwards for the words that spell *short*; return the start index.

    Schwartz and Hearst's rule: take the characters of the short form from right
    to left and look for each one to the left of the previous match.  A comma or
    a space inside the window is harmless; the first letter of the long form must
    match the first letter of the short form, which is what keeps "see (Figure 2)"
    out.
    """
    cursor = open_paren
    position = None
    for char in reversed([item for item in short if item.isalnum()]):
        wanted = char.casefold()
        found = -1
        for index in range(cursor - 1, max(-1, open_paren - _LONG_FORM_WINDOW) - 1, -1):
            if text[index].casefold() == wanted:
                found = index
                break
        if found < 0:
            return None
        position = found
        cursor = found
    start = position
    if start is None or start >= open_paren:
        return None
    # The rightmost occurrence of the first short-form letter can sit inside a
    # word (the "c" of "Cyclic"): walk back to the start of that word, which is
    # what the authors actually wrote before the parenthesis.
    while start > 0 and (text[start - 1].isalnum() or text[start - 1] in "-_"):
        start -= 1
    while start < open_paren and text[start] in " \t\n\"'":
        start += 1
    long_form = text[start:open_paren].strip()
    if not long_form or len(long_form) < len(short):
        return None
    if long_form[0].casefold() != short[0].casefold():
        return None
    if not any(ch.isalpha() for ch in long_form):
        return None
    return start


def extract_local_abbreviations(text: str) -> dict[str, LocalAbbreviation]:
    """Every abbreviation this article defines, keyed by its short form.

    Pure and deterministic: the same text yields the same definitions, so the
    extractor can expand a facet value without asking the model again.  A short
    form defined twice keeps its first definition.
    """
    found: dict[str, LocalAbbreviation] = {}
    for match in _SHORT_FORM.finditer(text):
        short = match.group(1)
        if not _is_short_form(short):
            continue
        start = _match_long_form(text, match.start(), short)
        if start is None:
            continue
        long_form = " ".join(text[start : match.start()].split())
        if not long_form:
            continue
        existing = found.get(short)
        if existing is not None:
            continue
        found[short] = LocalAbbreviation(short=short, long=long_form, offsets=(start, match.end()))
    return found


def expand_abbreviations(value: str, abbreviations: Mapping[str, LocalAbbreviation]) -> str:
    """Replace known short forms in a facet value with the authors' long form.

    Whole tokens only ("KD" in "KD vs SD-UR" expands; "KDA" does not), longest
    short form first so "SD-UR" wins over "UR".  Values without a definition are
    returned unchanged: the expansion is evidence from the same article, never a
    guess from an external dictionary.
    """
    expanded = value
    for short in sorted(abbreviations, key=len, reverse=True):
        if not short:
            continue
        pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(short)}(?![A-Za-z0-9_])")
        expanded = pattern.sub(abbreviations[short].long, expanded)
    return expanded

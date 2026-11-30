"""One way to spell a name, for matching it against free text.

Identity (`models.normalize_entity_name`) stays exact: "IL-6" and "IL6" are
different identity keys, and a stored name is never rewritten.  Matching is a
different question: a facet value says "ketogenic diets", the corpus entity is
"ketogenic diet", and a whole-value comparison would call them different
conditions.  This module folds the number of a name -- conservatively, only the
plural endings that are unambiguous -- so that matching sees one condition.

Plural folding is applied to both sides: to the corpus names when the index is
built and to the text it is matched against.  It never touches the payload.
"""

from __future__ import annotations

from lise.models import normalize_entity_name

__all__ = ["match_form"]

#: Endings that a trailing "s" does not make plural: "analysis", "status",
#: "doses" stays whole because a wrong singular is worse than a missed plural.
_NOT_PLURAL = ("ss", "us", "is", "ses", "ous", "ics")

#: "ies" plurals whose singular is not made by the rule: "species", "series".
_IES_EXCEPTIONS = frozenset({"species", "series", "rabies"})


def _singular(word: str) -> str:
    """Fold one lower-case token to its singular, or return it unchanged."""
    if len(word) < 4 or word.endswith(_NOT_PLURAL):
        return word
    if word in _IES_EXCEPTIONS:
        return word
    if word.endswith("ies") and len(word) > 3:
        return word[:-3] + "y"
    if word.endswith("s"):
        return word[:-1]
    return word


def match_form(value: str) -> str:
    """The form of a name used for matching: folded case, spacing and number.

    "Standard Diets" and "standard diet" match; "SD-UR" stays a distinct
    spelling (its hyphen and letters are untouched) and is resolved through an
    alias, not through folding.
    """
    text = normalize_entity_name(value)
    return " ".join(_singular(token) for token in text.split(" "))

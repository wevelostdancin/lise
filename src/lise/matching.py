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

import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from lise.lexicon import synonyms as _synonyms
from lise.models import ValidationError, normalize_entity_name

__all__ = [
    "MIN_MENTION_NAME_CHARS",
    "CorpusNames",
    "NameIndex",
    "match_form",
]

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


#: A shorter name is too ambiguous to match in a mention: "IL" is a word, "p53"
#: is a gene.  Three characters keep the useful aliases and drop the noise.  The
#: resolver reads the whole index, so the floor belongs to the mention caller.
MIN_MENTION_NAME_CHARS = 3


def _is_name_char(char: str) -> bool:
    """A character that may not touch a matched name from the outside."""
    return char.isalnum() or char == "_"


def _bounded(text: str, start: int, end: int, name: str) -> bool:
    """Whether a match is a word, not a fragment of a longer token."""
    before_blocked = name[0].isalnum() and start > 0 and _is_name_char(text[start - 1])
    after_blocked = name[-1].isalnum() and end < len(text) and _is_name_char(text[end])
    return not (before_blocked or after_blocked)


class _TrieNode:
    """One character of the name trie; a terminal carries the node owners."""

    __slots__ = ("children", "name", "owners")

    def __init__(self) -> None:
        self.children: dict[str, _TrieNode] = {}
        self.name = ""
        self.owners: list[tuple[str, str]] = []


class NameIndex:
    """Every corpus name compiled into one trie, matched in one pass.

    Two callers ask two different questions of the same names, and both are
    kept: `matches` is the mention rule (leftmost-longest, one span per
    position), `names_in` is the comparison rule (every name the value names,
    nested ones included).  The boundary rule treats alphanumerics and the
    underscore as name characters, so "il-6" does not match inside "il-6b",
    while "il-6 levels" and "il-6-receptor" still match it.
    """

    def __init__(
        self,
        names: Iterable[tuple[str, str, str]],
        *,
        min_chars: int = 0,
    ) -> None:
        if isinstance(min_chars, bool) or not isinstance(min_chars, int) or min_chars < 0:
            raise ValidationError("min_chars must be a non-negative integer")
        self._root = _TrieNode()
        self._min_chars = min_chars
        forms: set[str] = set()
        for entity_type, raw_name, node_id in names:
            name = match_form(str(raw_name))
            if len(name) < min_chars or not name:
                continue
            node = self._root
            for char in name:
                node = node.children.setdefault(char, _TrieNode())
            node.name = name
            owner = (entity_type, node_id)
            if owner not in node.owners:
                node.owners.append(owner)
            forms.add(name)
        #: Longest first: co-token removal and callers that iterate names.
        self.names: tuple[str, ...] = tuple(sorted(forms, key=lambda name: (-len(name), name)))

    def __len__(self) -> int:
        return len(self.names)

    def _prepare(self, text: str) -> str:
        try:
            return match_form(str(text))
        except ValidationError:
            return ""

    def _best(self, text: str, start: int) -> tuple[int, str, tuple[tuple[str, str], ...]] | None:
        node = self._root
        cursor = start
        best: tuple[int, str, tuple[tuple[str, str], ...]] | None = None
        while cursor < len(text) and text[cursor] in node.children:
            node = node.children[text[cursor]]
            cursor += 1
            if node.owners and _bounded(text, start, cursor, node.name):
                best = (cursor, node.name, tuple(node.owners))
        return best

    def matches(self, text: str) -> list[tuple[int, int, str, tuple[tuple[str, str], ...]]]:
        """Return non-overlapping leftmost-longest bounded matches."""
        prepared = self._prepare(text)
        found: list[tuple[int, int, str, tuple[tuple[str, str], ...]]] = []
        index = 0
        while index < len(prepared):
            best = self._best(prepared, index)
            if best is None:
                index += 1
                continue
            end, name, owners = best
            found.append((index, end, name, owners))
            index = end
        return found

    def names_in(self, text: str) -> dict[str, frozenset[str]]:
        """Every bounded name the text names, as name -> owner node ids.

        Unlike `matches`, this does not skip a nested name: a value that spells
        "tumour growth" names both that phrase and any shorter name it contains,
        and the caller decides what to do with an ambiguous spelling.
        """
        prepared = self._prepare(text)
        found: dict[str, frozenset[str]] = {}
        if not prepared:
            return found
        for start in range(len(prepared)):
            node = self._root
            cursor = start
            while cursor < len(prepared) and prepared[cursor] in node.children:
                node = node.children[prepared[cursor]]
                cursor += 1
                if node.owners and _bounded(prepared, start, cursor, node.name):
                    found[node.name] = frozenset(node_id for _, node_id in node.owners)
        return found

    def owners_of(self, name: str) -> frozenset[str]:
        """The node ids that own exactly this name, or none."""
        form = self._prepare(name)
        if not form:
            return frozenset()
        node = self._root
        for char in form:
            child = node.children.get(char)
            if child is None:
                return frozenset()
            node = child
        return frozenset(node_id for _, node_id in node.owners)


@dataclass(frozen=True)
class CorpusNames:
    """The corpus vocabulary at one entity_names_epoch.

    Built once per epoch by the kernel: the names, their synonym map and every
    NameIndex derived from them are shared by the resolver, the novelty cloner,
    the extractor and the ranker. A new epoch means a new snapshot; an old
    snapshot stays valid for callers that already hold it.
    """

    epoch: int
    names: tuple[tuple[str, str, str], ...]
    synonyms: Mapping[str, frozenset[str]]
    _indexes: dict[int, NameIndex] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    _lock: threading.Lock = field(
        default_factory=threading.Lock, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        """Freeze the synonym map whatever construction path was used."""
        object.__setattr__(self, "synonyms", MappingProxyType(dict(self.synonyms)))

    @classmethod
    def from_names(cls, epoch: int, names: Iterable[tuple[str, str, str]]) -> CorpusNames:
        """Freeze one vocabulary: names and the synonym map are read together."""
        frozen = tuple(names)
        return cls(epoch=epoch, names=frozen, synonyms=_synonyms(frozen))

    def index(self, min_chars: int = 0) -> NameIndex:
        """One trie per minimum length, built on first use and then reused."""
        if isinstance(min_chars, bool) or not isinstance(min_chars, int) or min_chars < 0:
            raise ValidationError("min_chars must be a non-negative integer")
        with self._lock:
            index = self._indexes.get(min_chars)
            if index is None:
                index = NameIndex(self.names, min_chars=min_chars)
                self._indexes[min_chars] = index
            return index

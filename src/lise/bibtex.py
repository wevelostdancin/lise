"""BibTeX export built only from papers already stored in the corpus."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from lise.store import CorpusStore

__all__ = ["export_bibtex", "render_bibtex"]


def _field(value: object) -> str:
    """Make one payload value safe inside a braced BibTeX field."""
    text = str(value).replace("{", "(").replace("}", ")")
    return " ".join(text.splitlines())


def render_bibtex(papers: Sequence[Mapping[str, Any]]) -> str:
    """Render stored paper payloads as BibTeX @article entries."""
    if not papers:
        return ""
    entries: list[str] = []
    used: dict[str, int] = {}
    for index, paper in enumerate(papers, start=1):
        base = f"pmid{paper['pmid']}" if paper.get("pmid") else f"paper{index}"
        used[base] = used.get(base, 0) + 1
        key = base if used[base] == 1 else f"{base}_{used[base]}"
        fields: list[tuple[str, Any]] = [
            ("title", paper.get("title", "")),
            ("author", " and ".join(str(name) for name in paper.get("authors") or ())),
            ("year", paper.get("year", "")),
        ]
        for name in ("pmid", "doi"):
            if paper.get(name):
                fields.append((name, paper[name]))
        lines = [f"@article{{{key},"]
        lines.extend(f"  {name} = {{{_field(value)}}}," for name, value in fields)
        lines.append("}")
        entries.append("\n".join(lines))
    return "\n\n".join(entries) + "\n"


def export_bibtex(
    corpus: CorpusStore,
    *,
    topic_id: str | None = None,
    session_id: str | None = None,
    paper_ids: Sequence[str] | None = None,
    limit: int | None = None,
) -> str:
    """Export at most limit papers of one topic, one session or an explicit pool.

    The explicit pool is what a web run exports: the papers it was given, in
    the order it was given them, without inventing a topic to hang them on.
    """
    if paper_ids is not None:
        scope = "the run pool"
        found = corpus.get_many(list(dict.fromkeys(str(paper_id) for paper_id in paper_ids)))
        entities = [
            found[paper_id]
            for paper_id in dict.fromkeys(str(paper_id) for paper_id in paper_ids)
            if paper_id in found and found[paper_id].kind == "paper"
        ]
    elif topic_id is not None:
        scope = f"topic {topic_id}"
        entities = corpus.by_topic(topic_id, kind="paper")
    elif session_id is not None:
        scope = f"session {session_id}"
        entities = [entity for entity in corpus.by_session(session_id) if entity.kind == "paper"]
    else:
        raise ValueError("bibtex export needs a topic_id, a session_id or a paper pool")
    if limit is not None:
        entities = entities[:limit] if limit > 0 else []
    if not entities:
        raise ValueError(f"no papers in {scope}")
    return render_bibtex([entity.payload for entity in entities])

"""The atlas command line: the corpus as a runnable application.

Atlas is a library first, but a knowledge carrier also has to be openable by a
human: inspect what a session attached, list the research threads, export the
bibliography of a topic, and read the audit journal. Every command works on one
SQLite file and never writes anything but that file.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from atlas import __version__
from atlas.kernel import SqliteKernel
from atlas.models import CorpusEntity
from atlas.store import SqliteCorpusStore
from atlas.tools.cite import render_bibtex
from atlas.topics import list_topics

__all__ = ["main"]


def _kernel(args: argparse.Namespace) -> SqliteKernel:
    """Open the database the command was given (creating it when absent)."""
    return SqliteKernel(Path(args.db))


def _entity_line(entity: CorpusEntity) -> str:
    """One line per entity: kind, id, and the shortest human-meaningful field."""
    payload: dict[str, Any] = entity.payload or {}
    title = (
        payload.get("title")
        or payload.get("text")
        or payload.get("name")
        or payload.get("description")
        or ""
    )
    title = " ".join(str(title).split())
    if len(title) > 90:
        title = title[:87] + "..."
    scope = entity.topic_id or entity.session_id or "-"
    return f"{entity.kind:16} {entity.id[:12]}  {scope:12}  {title}"


def cmd_init(args: argparse.Namespace) -> int:
    """Create or migrate the schema and report its version."""
    with _kernel(args) as kernel:
        print(f"atlas {__version__}: {args.db} (schema v{kernel.schema_version})")
    return 0


def cmd_topics(args: argparse.Namespace) -> int:
    """List research threads with the size of their accumulated corpus."""
    with _kernel(args) as kernel:
        topics = list_topics(kernel)
        if not topics:
            print("no topics yet")
            return 0
        for topic in topics:
            counts = " ".join(f"{name}={value}" for name, value in topic["counts"].items())
            print(f"{topic['id'][:12]}  {topic['title']}  ({counts})")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    """List the entities of a topic, a session, or the whole corpus."""
    with _kernel(args) as kernel:
        corpus = SqliteCorpusStore(kernel)
        if args.topic:
            entities = corpus.by_topic(args.topic, kind=args.kind)
        elif args.session:
            entities = [
                entity
                for entity in corpus.by_session(args.session)
                if args.kind is None or entity.kind == args.kind
            ]
        else:
            entities = corpus.search("", kind=args.kind, limit=args.limit)
        for entity in entities[: args.limit]:
            print(_entity_line(entity))
        if not entities:
            print("no entities")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    """Print one entity as JSON, with its links."""
    with _kernel(args) as kernel:
        corpus = SqliteCorpusStore(kernel)
        entity = corpus.get(args.entity_id)
        if entity is None:
            print(f"unknown entity: {args.entity_id}", file=sys.stderr)
            return 1
        print(
            json.dumps(
                {
                    "id": entity.id,
                    "kind": entity.kind,
                    "topic_id": entity.topic_id,
                    "session_id": entity.session_id,
                    "created_at": entity.created_at,
                    "payload": entity.payload,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return 0


def cmd_bibtex(args: argparse.Namespace) -> int:
    """Export the papers of a topic (or a session) as BibTeX."""
    with _kernel(args) as kernel:
        corpus = SqliteCorpusStore(kernel)
        if args.topic:
            entities = corpus.by_topic(args.topic, kind="paper")
        elif args.session:
            entities = [e for e in corpus.by_session(args.session) if e.kind == "paper"]
        else:
            entities = corpus.search("", kind="paper", limit=args.limit)
        if not entities:
            print("no papers in scope", file=sys.stderr)
            return 1
        text = render_bibtex([entity.payload for entity in entities])
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
            print(f"wrote {len(entities)} entries to {args.out}")
        else:
            sys.stdout.write(text)
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    """Print the last audit rows: who attached what, and when."""
    with _kernel(args) as kernel:
        with kernel.locked() as conn:
            rows = conn.execute(
                "SELECT actor, action, session_id, detail, created_at FROM audit"
                " ORDER BY id DESC LIMIT ?",
                (args.limit,),
            ).fetchall()
        if not rows:
            print("no audit rows")
            return 0
        for row in rows:
            print(f"{row['created_at']}  {row['actor']:10} {row['action']:20} {row['detail'][:80]}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """The command line: one database, six read-mostly commands."""
    parser = argparse.ArgumentParser(
        prog="atlas",
        description="Provenance-checked research corpus: inspect, export, audit.",
    )
    parser.add_argument("--version", action="version", version=f"atlas {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="create or migrate the database")
    init.add_argument("--db", required=True)
    init.set_defaults(func=cmd_init)

    topics = sub.add_parser("topics", help="list research topics")
    topics.add_argument("--db", required=True)
    topics.set_defaults(func=cmd_topics)

    listing = sub.add_parser("list", help="list corpus entities")
    listing.add_argument("--db", required=True)
    listing.add_argument("--topic")
    listing.add_argument("--session")
    listing.add_argument("--kind")
    listing.add_argument("--limit", type=int, default=50)
    listing.set_defaults(func=cmd_list)

    show = sub.add_parser("show", help="print one entity as JSON")
    show.add_argument("--db", required=True)
    show.add_argument("entity_id")
    show.set_defaults(func=cmd_show)

    bib = sub.add_parser("bibtex", help="export papers as BibTeX")
    bib.add_argument("--db", required=True)
    bib.add_argument("--topic")
    bib.add_argument("--session")
    bib.add_argument("--out")
    bib.add_argument("--limit", type=int, default=500)
    bib.set_defaults(func=cmd_bibtex)

    audit = sub.add_parser("audit", help="print the audit journal")
    audit.add_argument("--db", required=True)
    audit.add_argument("--limit", type=int, default=20)
    audit.set_defaults(func=cmd_audit)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command; the exit code is the process result."""
    parser = build_parser()
    args = parser.parse_args(argv)
    result: int = args.func(args)
    return result


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

"""Command-line interface for lise (entry point lise.cli:main)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path

from lise import __version__
from lise.artifacts import FileArtifactStore
from lise.bibtex import export_bibtex
from lise.kernel import SqliteKernel
from lise.service import citecheck, list_entities
from lise.store import SqliteCorpusStore
from lise.topics import list_topics

__all__ = ["build_parser", "main"]

_COUNT_FIELDS = {
    "paper": "papers",
    "claim": "claims",
    "method": "methods",
    "hypothesis": "hypotheses",
}


def _cmd_init(args: argparse.Namespace) -> int:
    """Create or migrate the schema and report the version."""
    with SqliteKernel(args.db) as kernel:
        print(f"lise {__version__}: {args.db} (schema v{kernel.schema_version})")
    return 0


def _cmd_topics(args: argparse.Namespace) -> int:
    """Print every topic with its entity counts."""
    with SqliteKernel(args.db) as kernel:
        topics = list_topics(kernel)
        if not topics:
            print("no topics yet")
            return 0
        for topic in topics:
            parts = [
                f"{plural}={topic[plural]}" for plural in _COUNT_FIELDS.values() if topic[plural]
            ]
            print(f"{topic['id'][:12]}  {topic['title']}  ({' '.join(parts)})")
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    """Print a short line per corpus entity."""
    with SqliteKernel(args.db) as kernel:
        rows = list_entities(
            kernel,
            session_id=args.session,
            topic_id=args.topic,
            kind=args.kind,
            limit=args.limit,
            offset=args.offset,
        )
    if not rows:
        print("no entities")
        return 0
    for row in rows:
        kind = str(row.get("kind") or "")
        entity_id = str(row.get("id") or "")
        scope = str(row.get("topic_id") or row.get("session_id") or "-")
        payload = row.get("payload")
        body = ""
        if isinstance(payload, Mapping):
            for key in ("title", "text", "description"):
                if payload.get(key):
                    body = str(payload[key])
                    break
        print(f"{kind[:16]:<16} {entity_id[:12]}  {scope[:12]:<12}  {body}")
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    """Print one entity and its outgoing links as JSON."""
    with SqliteKernel(args.db) as kernel:
        corpus = SqliteCorpusStore(kernel)
        entity = corpus.get(args.entity_id)
        if entity is None:
            print(f"unknown entity: {args.entity_id}", file=sys.stderr)
            return 1
        report = {
            "id": entity.id,
            "kind": entity.kind,
            "topic_id": entity.topic_id,
            "session_id": entity.session_id,
            "created_at": entity.created_at,
            "payload": entity.payload,
            "links": [asdict(link) for link in corpus.links_of(entity.id)],
        }
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_bibtex(args: argparse.Namespace) -> int:
    """Write the scope's papers as BibTeX to stdout or to a file."""
    with SqliteKernel(args.db) as kernel:
        corpus = SqliteCorpusStore(kernel)
        try:
            text = export_bibtex(
                corpus,
                topic_id=args.topic,
                session_id=args.session,
                limit=args.limit,
            )
        except ValueError as exc:
            message = str(exc)
            if message.startswith("no papers in"):
                print("no papers in scope", file=sys.stderr)
            else:
                print(message, file=sys.stderr)
            return 1
        if args.topic is not None:
            papers = corpus.by_topic(args.topic, kind="paper")
        elif args.session is not None:
            papers = [
                entity for entity in corpus.by_session(args.session) if entity.kind == "paper"
            ]
        else:
            papers = []
        papers = papers[: args.limit]
    if args.out is not None:
        args.out.write_text(text, encoding="utf-8")
        print(f"wrote {len(papers)} entries to {args.out}")
    else:
        sys.stdout.write(text)
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    """Print the latest audit rows, newest first."""
    with SqliteKernel(args.db) as kernel:
        rows = kernel.audit_page(args.limit)
    if not rows:
        print("no audit rows")
        return 0
    for row in rows:
        actor = str(row["actor"])[:10]
        action = str(row["action"])[:20]
        detail = str(row["detail"])[:80]
        print(f"{row['created_at']}  {actor:<10} {action:<20} {detail}")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    """Print a citation report; exit 1 for an unknown or failing hypothesis."""
    with SqliteKernel(args.db) as kernel:
        corpus = SqliteCorpusStore(kernel)
        entity = corpus.get(args.hypothesis_id)
        if entity is None or entity.kind != "hypothesis":
            print(f"unknown hypothesis: {args.hypothesis_id}", file=sys.stderr)
            return 1
        artifacts = FileArtifactStore(args.artifacts) if args.artifacts is not None else None
        report = citecheck(
            kernel,
            args.hypothesis_id,
            artifact_store=artifacts,
            require_artifact=args.require_artifacts,
        )
    print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report.ok else 1


def build_parser() -> argparse.ArgumentParser:
    """Build the lise parser; every subcommand requires --db."""
    parser = argparse.ArgumentParser(prog="lise", description="Provenance-checked research corpus")
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, handler: Callable[[argparse.Namespace], int]) -> argparse.ArgumentParser:
        command = commands.add_parser(name)
        command.add_argument("--db", required=True, type=Path)
        command.set_defaults(handler=handler)
        return command

    add("init", _cmd_init)
    add("topics", _cmd_topics)

    listing = add("list", _cmd_list)
    listing.add_argument("--topic")
    listing.add_argument("--session")
    listing.add_argument("--kind")
    listing.add_argument("--limit", type=int, default=50)
    listing.add_argument("--offset", type=int, default=0)

    show = add("show", _cmd_show)
    show.add_argument("entity_id")

    bib = add("bibtex", _cmd_bibtex)
    bib.add_argument("--topic")
    bib.add_argument("--session")
    bib.add_argument("--out", type=Path)
    bib.add_argument("--limit", type=int, default=500)

    audit = add("audit", _cmd_audit)
    audit.add_argument("--limit", type=int, default=20)

    check = add("check", _cmd_check)
    check.add_argument("hypothesis_id")
    check.add_argument("--artifacts", type=Path)
    check.add_argument("--require-artifacts", action="store_true")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse argv, run the selected command and return its exit code."""
    args = build_parser().parse_args(argv)
    handler: Callable[[argparse.Namespace], int] = args.handler
    return handler(args)

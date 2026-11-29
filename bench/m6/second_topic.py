#!/usr/bin/env python3
"""Attach a curated entity vocabulary to one session and link mentions.

The second-topic corpus has no entity layer: ingestion and extraction are
topic-blind, but the novelty cluster needs an arm entity to group claims. This
script attaches the topic's entities and runs the deterministic mention
extractor; it does not touch claims, edges or the schema beyond mentions.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from lise import service
from lise.extract import MentionScope, extract_mentions
from lise.kernel import SqliteKernel
from lise.models import EntityNode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--entities", type=Path, required=True)
    parser.add_argument("--session", default="second")
    args = parser.parse_args(argv)

    records = json.loads(args.entities.read_text(encoding="utf-8"))["entities"]
    with SqliteKernel(args.db) as kernel:
        for record in records:
            service.attach_entity(
                kernel,
                EntityNode(
                    type=record["type"],
                    label=record["label"],
                    aliases=tuple(record.get("aliases") or ()),
                    source="curated-second-topic",
                ),
                session_id=args.session,
                run_id="second-entities",
            )
        report = extract_mentions(
            kernel,
            MentionScope(session_id=args.session),
            run_id="second-mentions",
        )
    print(
        json.dumps(
            {
                "entities": len(records),
                "mentions_written": report.mentions_written,
                "mentions_existing": report.mentions_existing,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

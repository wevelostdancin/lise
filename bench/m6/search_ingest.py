#!/usr/bin/env python3
"""Expand the corpus along one question: OpenAlex search -> deterministic ingest.

Search only proposes identifiers; every paper still goes through the normal
ingest gates (allow-list, licence, retraction, JATS offsets). Product code knows
nothing about OpenAlex search.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from lise.artifacts import FileArtifactStore
from lise.ingest.cache import HttpCache
from lise.ingest.http import HttpClient
from lise.ingest.pipeline import Ingestor, IngestPolicy
from lise.kernel import SqliteKernel


def search(query: str, limit: int, mailto: str, per_page: int = 50) -> list[str]:
    found: list[str] = []
    cursor = "*"
    while len(found) < limit and cursor:
        url = "https://api.openalex.org/works?" + urllib.parse.urlencode(
            {
                "search": query,
                "per-page": per_page,
                "cursor": cursor,
                "filter": "is_oa:true,has_doi:true,has_pmcid:true,type:article",
                "mailto": mailto,
            }
        )
        with urllib.request.urlopen(url, timeout=30) as response:
            data = json.load(response)
        for work in data.get("results", []):
            digits = str((work.get("ids") or {}).get("pmcid") or "").rsplit("/", 1)[-1]
            if digits.startswith("PMC"):
                found.append("pmcid:" + digits)
            elif digits.isdigit():
                found.append("pmcid:PMC" + digits)
            if len(found) >= limit:
                break
        cursor = (data.get("meta") or {}).get("next_cursor")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--query", required=True)
    parser.add_argument("--limit", type=int, default=40)
    parser.add_argument("--session", default="m6")
    parser.add_argument("--mailto", default=os.environ.get("LISE_MAILTO", "lise@example.org"))
    parser.add_argument("--artifacts", type=Path, help="defaults to <db>.artifacts")
    parser.add_argument("--batch", type=int, default=20)
    args = parser.parse_args(argv)

    identifiers = search(args.query, args.limit, args.mailto)
    if not identifiers:
        print("no open-access records with a PMCID", file=sys.stderr)
        return 1
    artifacts = FileArtifactStore(args.artifacts or Path(f"{args.db}.artifacts"))
    totals: dict[str, int] = {}
    full_text = 0
    with SqliteKernel(args.db) as store, HttpCache(f"{args.db}.http-cache.db") as cache:
        ingestor = Ingestor(
            store, artifacts, client=HttpClient(contact=args.mailto), cache=cache
        )
        for start in range(0, len(identifiers), args.batch):
            report = ingestor.ingest(
                identifiers[start : start + args.batch],
                session_id=args.session,
                policy=IngestPolicy(),
            )
            for item in report.items:
                totals[item.status] = totals.get(item.status, 0) + 1
                full_text += int(bool(item.full_text))
            print(
                f"batch {start // args.batch + 1}: {len(report.items)} items,"
                f" totals {json.dumps(totals, sort_keys=True)}",
                file=sys.stderr,
            )
    print(
        json.dumps(
            {
                "query": args.query,
                "requested": len(identifiers),
                "full_text": full_text,
                "statuses": dict(sorted(totals.items())),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0 if totals.get("attached", 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Rebuild the golden corpus offline from the checked-in JATS cache.

`real2.db` lived in `/tmp` and is gone, but the raw JATS of all eight golden
articles is checked in under `cache/` and parsing it with the product parser
reproduces the recorded artifact digest exactly.  This script attaches the eight
papers with their full text, so the extraction and scoring commands of the
README can run again without the network.

Usage:
  uv run python bench/golden/real/rebuild_db.py --db /tmp/lise-real/real2.db
  uv run python bench/golden/real/verify.py --db /tmp/lise-real/real2.db
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from lise.artifacts import FileArtifactStore  # noqa: E402
from lise.ingest.jats import parse_jats  # noqa: E402
from lise.kernel import SqliteKernel  # noqa: E402
from lise.models import Paper  # noqa: E402
from lise.service import attach_paper  # noqa: E402

GOLDEN = Path(__file__).resolve().parent
CACHE = GOLDEN / "cache"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=CACHE)
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()

    manifest = json.loads((GOLDEN / "papers.json").read_text(encoding="utf-8"))
    artifacts = FileArtifactStore(args.artifacts or Path(f"{args.db}.artifacts"))
    args.db.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, object]] = []
    with SqliteKernel(args.db) as store:
        for item in manifest["papers"]:
            raw = (args.cache / f"{item['case']}.full.xml").read_bytes()
            text = parse_jats(raw).text
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if digest != item["artifact_sha256"]:
                raise SystemExit(f"{item['case']}: parsed text digest differs from the manifest")
            published_at = str(item.get("published_at") or "")
            paper = Paper(
                title=str(item["title"]),
                authors=("Unknown",),
                year=int(published_at[:4]) if published_at[:4].isdigit() else 2024,
                pmid=item.get("pmid"),
                pmcid=item.get("pmcid"),
                doi=item.get("doi"),
                source="europepmc",
                published_at=published_at,
                license=str(item.get("license") or ""),
                allowed_use=str(item.get("allowed_use") or "unknown"),
                is_retracted=bool(item.get("is_retracted")),
                retraction_checked_at=item.get("retraction_checked_at"),
            )
            paper_id = attach_paper(
                store,
                paper,
                session_id="golden-rebuild",
                artifact_store=artifacts,
                artifact_text=text,
            )
            rows.append({"case": item["case"], "paper_id": paper_id, "chars": len(text)})
    print(
        json.dumps(
            {"db": str(args.db), "papers": len(rows), "cases": rows},
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

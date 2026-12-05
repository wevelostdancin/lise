#!/usr/bin/env python3
"""Rebuild a measurement corpus from the checked-in extraction artifacts.

The live `m6.db` used by `bench/conflict/check.py` lived in `/tmp/lise-real`
and is not reproducible from the repository: the corpus, its HTTP cache and its
artifacts are gone.  What *is* checked in is the extraction output of every
paper of the conflict cluster: the M6 leap run, the two expansion batches and
the M7 outcomes re-extraction.  This script turns that output back into a
SQLite corpus so the conflict checker has something to measure against offline.

It is a bench fixture, not the product ingest path: claims are inserted with
their recorded quotes and (when available) offsets, papers are synthesised from
the run manifests, and mentions are produced by the deterministic
`extract_mentions` producer.  Nothing here runs a model.

Source priority follows the corpus history: the M6 leap run first, then the
expansion batches that were merged into m6.db, then the M7 re-extraction, which
is the only source for the papers neither earlier batch carries.

Offsets absent from the dumps are marked synthetic: the fixture keeps the quote
whole, records the fact in synthetic_offsets.json next to the database and never
pretends the span was located by lise.

Usage:
  uv run python bench/conflict/rebuild_corpus.py --out .bench-cache/conflict_v1/conflict.db
  uv run python bench/conflict/check.py --db .bench-cache/conflict_v1/conflict.db
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from lise.extract import MentionScope, extract_mentions  # noqa: E402
from lise.kernel import SqliteKernel  # noqa: E402
from lise.models import canonical_payload  # noqa: E402

M6_DIR = ROOT / "bench" / "m6"
M7_DIR = ROOT / "bench" / "m7" / "outcomes"
ENTITY_FILES = ("entities.json", "entities-keto.json", "entities-probio.json")


def _load_claims(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data.get("claims") or [])


def _m6_live() -> dict[str, dict[str, Any]]:
    """PMCID -> claims from the M6 leap extraction (the m6.db primary source)."""
    found: dict[str, dict[str, Any]] = {}
    for path in sorted((M6_DIR / "live-new").glob("*.json")):
        claims = _load_claims(path)
        if claims:
            found[path.stem] = {"claims": claims}
    return found


def _m6_expand() -> dict[str, dict[str, Any]]:
    """PMCID -> claims from the expansion batches merged into m6.db."""
    found: dict[str, dict[str, Any]] = {}
    for directory in (M6_DIR / "expand", M6_DIR / "expand2"):
        for path in sorted(directory.glob("*.answer.json")):
            if ".select.answer." in path.name:
                continue
            claims = _load_claims(path)
            if claims:
                found[path.stem.split(".")[0]] = {"claims": claims}
    return found


def _m7() -> dict[str, dict[str, Any]]:
    """PMCID -> claims from the M7 outcomes re-extraction."""
    manifest = {
        row["pmcid"]: row
        for row in json.loads((M7_DIR / "extract-manifest.json").read_text(encoding="utf-8"))
    }
    found: dict[str, dict[str, Any]] = {}
    for pmcid, row in manifest.items():
        path = M7_DIR / f"{pmcid}.answer.json"
        if not path.exists():
            continue
        claims = _load_claims(path)
        if claims:
            found[pmcid] = {
                "claims": claims,
                "title": row.get("title") or pmcid,
                "published_at": row.get("published_at") or "",
            }
    return found


def _paper_payload(pmcid: str, title: str, published_at: str) -> dict[str, Any]:
    year = 2018
    if len(published_at) >= 4 and published_at[:4].isdigit():
        year = int(published_at[:4])
    return canonical_payload(
        "paper",
        {
            "title": title,
            "authors": ["unknown"],
            "year": year,
            "pmcid": pmcid,
            "source": "manual",
            "allowed_use": "open",
            "published_at": published_at or f"{year}-01-01",
        },
    )


def _claim_body(claim: dict[str, Any], paper_id: str) -> tuple[dict[str, Any], bool] | None:
    quote = str(claim.get("quote") or "").strip()
    if not quote or not claim.get("facets"):
        return None
    offsets = claim.get("quote_offsets")
    synthetic = False
    located = False
    if isinstance(offsets, list) and len(offsets) == 2:
        try:
            located = int(offsets[1]) - int(offsets[0]) == len(quote)
        except (TypeError, ValueError):
            located = False
    if not located:
        # The expansion and M7 dumps record no offsets; the fixture keeps the
        # quote whole and records the substitution in synthetic_offsets.json, so
        # no reader mistakes the span for a located one.
        offsets = [0, len(quote)]
        synthetic = True
    body = {
        "text": str(claim.get("text") or quote),
        "paper_id": paper_id,
        "locator": str(claim.get("locator") or "unknown"),
        "quote": quote,
        "quote_offsets": offsets,
        "facets": dict(claim["facets"]),
    }
    return body, synthetic


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(".bench-cache/conflict_v1/conflict.db"))
    args = parser.parse_args()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.out.exists():
        args.out.unlink()

    sources: list[dict[str, dict[str, Any]]] = []
    for loader in (_m6_live, _m6_expand, _m7):
        sources.append(loader())
    chosen: dict[str, dict[str, Any]] = {}
    for source in reversed(sources):
        chosen.update(source)

    with SqliteKernel(args.out) as store:
        corpus = store.corpus()
        paper_ids: dict[str, str] = {}
        for pmcid, row in sorted(chosen.items()):
            payload = _paper_payload(
                pmcid, str(row.get("title") or pmcid), str(row.get("published_at") or "")
            )
            paper_ids[pmcid] = corpus.add_entity("paper", payload, session_id="conflict-fixture")

        entities = 0
        for name in ENTITY_FILES:
            path = ROOT / "bench" / "m3" / name
            for spec in json.loads(path.read_text(encoding="utf-8"))["entities"]:
                payload = canonical_payload(
                    "entity",
                    {
                        "type": spec["type"],
                        "label": spec["label"],
                        "aliases": list(spec.get("aliases") or ()),
                        "source": "manual",
                    },
                )
                corpus.add_entity("entity", payload, session_id="conflict-fixture")
                entities += 1

        claims = 0
        synthetic_offsets: list[dict[str, str]] = []
        for pmcid, row in sorted(chosen.items()):
            paper_id = paper_ids[pmcid]
            for claim in row["claims"]:
                built = _claim_body(claim, paper_id)
                if built is None:
                    continue
                body, synthetic = built
                if synthetic:
                    synthetic_offsets.append(
                        {"pmcid": pmcid, "locator": str(body["locator"])}
                    )
                claim_id = corpus.add_entity(
                    "claim", canonical_payload("claim", body), session_id="conflict-fixture"
                )
                corpus.link(
                    claim_id,
                    paper_id,
                    "claim_of",
                    justification="fixture claim",
                    source="bench/conflict",
                )
                claims += 1

        store.add_audit("agent", "conflict_fixture", "conflict-fixture", f"{claims} claims")
        report = extract_mentions(store, MentionScope(), run_id="conflict-fixture")

    sidecar = args.out.with_name("synthetic_offsets.json")
    sidecar.write_text(
        json.dumps(
            {"count": len(synthetic_offsets), "claims": synthetic_offsets},
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "db": str(args.out),
                "papers": len(chosen),
                "claims": claims,
                "entities": entities,
                "mentions": report.mentions_written,
                "synthetic_offsets": len(synthetic_offsets),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

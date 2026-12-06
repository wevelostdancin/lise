"""Build a real lake from Europe PMC for the local-first pilot.

The lake is the product's own retrieval substrate: one local SQLite catalogue
with BM25 over titles and abstracts. This builder streams a Europe PMC query
into it with a cursor, so a few hundred thousand real records fit on a laptop
without ever holding the answer set in memory:

    .venv/bin/python -m bench.pilot.build_lake \
        --db data/pilot/lake.db --max-records 300000 \
        --query '(TITLE_ABS:"drug resistance" OR TITLE_ABS:"targeted therapy") AND TITLE_ABS:cancer'

Every page is upserted immediately (idempotent by work_id), and the cursor is
persisted next to the database, so a killed build resumes instead of restarting.
No API key is needed; Europe PMC is the open source of record here.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from lise_lake.store import LakeStore

__all__ = ["build", "fetch_page", "row_of"]

EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
_TAGS = re.compile(r"<[^>]+>")
_ENTITIES = (("&lt;", "<"), ("&gt;", ">"), ("&amp;", "&"), ("&#39;", "'"), ("&quot;", '"'))
_PACING_SECONDS = 0.2


def _clean(text: Any) -> str:
    value = str(text or "")
    for raw, cooked in _ENTITIES:
        value = value.replace(raw, cooked)
    return " ".join(_TAGS.sub(" ", value).split())


def fetch_page(
    query: str, cursor: str, page_size: int, *, sort: str = "", timeout: float = 120.0
) -> dict[str, Any]:
    """Fetch one cursor page; retries with backoff, no silent truncation."""
    params = {
        "query": query,
        "format": "json",
        "pageSize": str(page_size),
        "resultType": "core",
        "cursorMark": cursor,
    }
    if sort:
        params["sort"] = sort
    url = EPMC + "?" + urllib.parse.urlencode(params)
    error: Exception | None = None
    for attempt in range(5):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                return json.load(response)
        except Exception as exc:  # network is an external dependency of the pilot
            error = exc
            time.sleep(min(30.0, 2.0**attempt))
    raise RuntimeError(f"europe pmc page failed after retries: {error}") from error


def row_of(record: dict[str, Any]) -> dict[str, Any] | None:
    """Map one Europe PMC core record onto a lake work; None if unusable."""
    title = _clean(record.get("title"))
    if not title:
        return None
    pmid = str(record.get("pmid") or "").strip()
    source_id = str(record.get("id") or "").strip()
    work_id = f"epmc:{pmid or source_id}"
    if not (pmid or source_id):
        return None
    year = record.get("pubYear")
    try:
        year_value = int(year) if year is not None else None
    except (TypeError, ValueError):
        year_value = None
    doi = str(record.get("doi") or "").strip().lower()
    if doi.startswith("https://doi.org/"):
        doi = doi[len("https://doi.org/") :]
    return {
        "work_id": work_id,
        "doi": doi,
        "pmid": pmid,
        "pmcid": str(record.get("pmcid") or "").strip(),
        "title": title,
        "abstract": _clean(record.get("abstractText")),
        "year": year_value,
        "published_day": str(record.get("firstPublicationDate") or "").strip(),
        "is_oa": str(record.get("isOpenAccess") or "").upper() == "Y",
        "license": str(record.get("license") or "").strip(),
        "is_retracted": str(record.get("isRetracted") or "").upper() == "Y",
        "cited_by_count": int(record.get("citedByCount") or 0),
    }


def _cursor_path(db: Path) -> Path:
    return db.with_suffix(db.suffix + ".cursor.json")


def build(
    db: Path,
    *,
    query: str,
    max_records: int,
    page_size: int,
    sort: str = "",
    resume: bool = True,
) -> dict[str, Any]:
    """Stream the query into the lake; return the counters for the report."""
    db.parent.mkdir(parents=True, exist_ok=True)
    cursor_path = _cursor_path(db)
    cursor = "*"
    written = 0
    if resume and cursor_path.is_file():
        saved = json.loads(cursor_path.read_text(encoding="utf-8"))
        cursor = str(saved.get("cursor") or "*")
        written = int(saved.get("written") or 0)
        print(f"resume at {cursor[:24]}... after {written} records", flush=True)

    started = time.monotonic()
    pages = 0
    with LakeStore(db) as lake:
        while written < max_records:
            page = fetch_page(query, cursor, page_size, sort=sort)
            rows = [
                row
                for record in page.get("resultList", {}).get("result", [])
                if (row := row_of(record))
            ]
            if rows:
                lake.upsert_works(rows)
            written += len(rows)
            pages += 1
            next_cursor = str(page.get("nextCursorMark") or "")
            if (
                not next_cursor
                or next_cursor == cursor
                or not page.get("resultList", {}).get("result")
            ):
                cursor = next_cursor or cursor
                break
            cursor = next_cursor
            cursor_path.write_text(
                json.dumps({"cursor": cursor, "written": written, "query": query}),
                encoding="utf-8",
            )
            if pages % 10 == 0:
                elapsed = max(0.001, time.monotonic() - started)
                print(
                    f"{written}/{max_records} records in {elapsed:.0f}s "
                    f"({written / elapsed:.0f}/s)",
                    flush=True,
                )
            time.sleep(_PACING_SECONDS)
        total = lake.counts()["works"]
    elapsed = time.monotonic() - started
    summary = {
        "db": str(db),
        "query": query,
        "written_this_run": written,
        "works_in_lake": total,
        "pages": pages,
        "seconds": round(elapsed, 1),
        "rate_per_second": round(written / max(0.001, elapsed), 1),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True), flush=True)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="stream a Europe PMC query into a lake")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--query", required=True)
    parser.add_argument("--max-records", type=int, default=300_000, dest="max_records")
    parser.add_argument("--page-size", type=int, default=1_000, dest="page_size")
    parser.add_argument("--sort", default="", help="europe pmc sort, e.g. 'CITED desc'")
    parser.add_argument("--no-resume", action="store_true", dest="no_resume")
    args = parser.parse_args(argv)
    build(
        args.db,
        query=args.query,
        max_records=args.max_records,
        page_size=max(1, min(1_000, args.page_size)),
        sort=args.sort,
        resume=not args.no_resume,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

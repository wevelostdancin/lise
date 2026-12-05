#!/usr/bin/env python3
"""How much a reader gains from the article's own abbreviation definitions.

Runs offline on the golden corpus: for each golden article, extract the short
forms the authors define, then expand the golden claim facets with them.  The
count of changed values is measured without a hand-written conditions
dictionary, which is exactly the cold-start gap the roadmap names.

Usage:
  uv run python bench/platform/abbrev_gain.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from lise.ingest.jats import parse_jats  # noqa: E402
from lise.lexicon import expand_abbreviations, extract_local_abbreviations  # noqa: E402

FACETS = ROOT / "bench" / "golden" / "real" / "facets.json"


def main() -> int:
    from bench.corpora.loader import ensure_corpus

    corpus_dir = ensure_corpus("golden_8")
    manifest = json.loads(
        (ROOT / "bench" / "corpora" / "manifest.json").read_text(encoding="utf-8")
    )
    cases = {item["case"]: item for item in manifest["corpora"]["golden_8"]["texts"]}
    golden = json.loads(FACETS.read_text(encoding="utf-8"))
    articles = 0
    definitions = 0
    values_total = 0
    values_changed = 0
    examples: list[dict[str, str]] = []
    for case in golden.get("cases", []):
        name = str(case.get("name") or case.get("case") or "")
        item = cases.get(name)
        if item is None:
            continue
        raw = (corpus_dir / "cache" / f"{name}.full.xml").read_bytes()
        text = parse_jats(raw).text
        abbreviations = extract_local_abbreviations(text)
        articles += 1
        definitions += len(abbreviations)
        for claim in case.get("claims", []):
            facets = claim.get("facets") or {}
            for key in ("intervention", "system", "outcome"):
                value = str(facets.get(key) or "")
                if not value:
                    continue
                values_total += 1
                expanded = expand_abbreviations(value, abbreviations)
                if expanded != value:
                    values_changed += 1
                    if len(examples) < 12:
                        examples.append(
                            {"case": name, "key": key, "before": value, "after": expanded}
                        )
    print(
        json.dumps(
            {
                "articles": articles,
                "definitions_found": definitions,
                "facet_values": values_total,
                "facet_values_expanded": values_changed,
                "examples": examples,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

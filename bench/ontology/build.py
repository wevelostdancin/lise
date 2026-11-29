#!/usr/bin/env python3
"""Build a grounding artifact from EBI OLS: exact names -> ontology CURIEs.

For every name (entity labels and aliases, facet values) the script asks OLS
for exact matches and keeps a term only when its label or a synonym normalises
to the same name. Ontology priority is fixed, so the artifact is deterministic;
ambiguity (two terms from the preferred ontologies for one name) is reported
and the name is left ungrounded rather than guessed.

The artifact is a cache of an external curated ontology, not a hand-made
dictionary: every row keeps the ontology, the CURIE, the ontology label and the
lookup URL, and licences are recorded per ontology (MeSH needs attribution,
MONDO/ChEBI are CC BY, UMLS is never used because its licence forbids shipping).

Usage:
  python bench/ontology/build.py --db /tmp/lise-real/relevance.db \
      --out bench/ontology/terms.json
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from lise.lexicon import fold

OLS = "https://www.ebi.ac.uk/ols4/api/search"
PRIORITY: tuple[str, ...] = (
    "chebi",
    "mondo",
    "doid",
    "ncit",
    "snomed",
    "efo",
    "obi",
    "go",
    "uberon",
    "cl",
    "hp",
    "mp",
    "pato",
    "foodon",
)
LICENSES = {
    "chebi": "CC BY 4.0",
    "mondo": "CC BY 4.0",
    "doid": "CC0",
    "ncit": "CC BY 4.0 (NCI terms)",
    "snomed": "SNOMED CT affiliate licence",
    "efo": "CC BY 4.0",
    "obi": "CC BY 4.0",
}


def _names(db: Path, include_facets: bool) -> list[str]:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    names: list[str] = []
    for row in conn.execute("SELECT payload FROM corpus_entities WHERE kind = 'entity'"):
        payload = json.loads(row["payload"])
        names.append(str(payload.get("label") or ""))
        names.extend(str(alias) for alias in payload.get("aliases") or ())
    if include_facets:
        for row in conn.execute("SELECT payload FROM corpus_entities WHERE kind = 'claim'"):
            facets = json.loads(row["payload"]).get("facets") or {}
            names.extend(
                str(facets.get(key) or "") for key in ("system", "intervention", "outcome")
            )
    conn.close()
    seen: dict[str, str] = {}
    for name in names:
        cleaned = " ".join(name.split())
        if len(cleaned) < 3:
            continue
        seen.setdefault(fold(cleaned), cleaned)
    return list(seen.values())


def _lookup(name: str, attempts: int = 3) -> list[dict]:
    query = urllib.parse.urlencode({"q": name, "rows": 20, "exact": "true"})
    request = urllib.request.Request(f"{OLS}?{query}", headers={"User-Agent": "lise-grounding/1.0"})
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                payload = json.load(response)
            return payload.get("response", {}).get("docs", [])
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise last if last is not None else RuntimeError(f"no answer for {name!r}")


CURIE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*:[A-Za-z0-9_.-]+")


def _curie(doc: dict) -> str:
    """A CURIE is PREFIX:LOCAL; OLS sometimes returns a bare numeric id."""
    return str(doc.get("obo_id") or doc.get("short_form") or "")


def _match(name: str, docs: list[dict]) -> tuple[dict | None, str]:
    wanted = fold(name)
    hits: list[dict] = []
    for doc in docs:
        ontology = str(doc.get("ontology_name") or "").lower()
        if ontology not in PRIORITY:
            continue
        if CURIE.fullmatch(_curie(doc)) is None:
            continue
        labels = [str(doc.get("label") or "")]
        labels += [str(synonym) for synonym in doc.get("synonym") or ()]
        if any(fold(label) == wanted for label in labels):
            hits.append(doc)
    if not hits:
        return None, "unmatched"
    hits.sort(key=lambda doc: PRIORITY.index(str(doc.get("ontology_name") or "").lower()))
    best = str(hits[0].get("ontology_name") or "").lower()
    same = [doc for doc in hits if str(doc.get("ontology_name") or "").lower() == best]
    curies = {_curie(doc) for doc in same}
    if len(curies) > 1:
        return None, "ambiguous"
    return same[0], "matched"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--delay", type=float, default=0.2)
    parser.add_argument("--include-facets", action="store_true")
    args = parser.parse_args(argv)

    rows: list[dict] = []
    unmatched = ambiguous = 0
    for name in _names(args.db, args.include_facets):
        try:
            docs = _lookup(name)
        except Exception as exc:
            rows.append({"name": name, "status": "error", "problem": str(exc)})
            continue
        doc, status = _match(name, docs)
        if doc is None:
            if status == "ambiguous":
                ambiguous += 1
            else:
                unmatched += 1
            rows.append({"name": name, "status": status})
        else:
            ontology = str(doc.get("ontology_name") or "").lower()
            rows.append(
                {
                    "name": name,
                    "status": "matched",
                    "curie": _curie(doc),
                    "label": str(doc.get("label") or ""),
                    "ontology": ontology,
                    "license": LICENSES.get(ontology, "see ontology"),
                    "iri": str(doc.get("iri") or ""),
                    "url": f"https://www.ebi.ac.uk/ols4/ontologies/{ontology}",
                }
            )
        time.sleep(args.delay)

    artifact = {
        "version": 1,
        "source": "EBI OLS4 exact search",
        "names_checked": len(rows),
        "matched": sum(1 for row in rows if row["status"] == "matched"),
        "unmatched": unmatched,
        "ambiguous": ambiguous,
        "errors": sum(1 for row in rows if row["status"] == "error"),
        "terms": [row for row in rows if row["status"] == "matched"],
    }
    args.out.write_text(json.dumps(artifact, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(
        f"checked {len(rows)}: matched {artifact['matched']},"
        f" unmatched {unmatched}, ambiguous {ambiguous}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

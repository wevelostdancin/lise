"""Build the compact ontology index from local dumps only.

The builder reads the dump formats a lab actually keeps around - a JSON export,
a TSV table, an OBO file - and writes one SQLite file keyed by the normalized
matching form. No download, no API, no network anywhere in this package.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lise.matching import match_form
from lise.models import ValidationError
from lise_ontology.schema import write_ontology

#: One row of the index before it is written.
TermRow = dict[str, Any]

_OBO_SYNONYM = re.compile(r'^synonym:\s+"([^"]+)"')


@dataclass(frozen=True)
class BuildReport:
    """What one build wrote: enough for a caller to log the result."""

    path: Path
    terms: int
    curies: int
    ontologies: tuple[str, ...]
    sources: tuple[str, ...]


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _term(
    *,
    curie: str,
    label: str,
    synonyms: Iterable[str] | str,
    ontology: str,
    entity_type: str,
    organism: str,
) -> dict[str, Any]:
    # A JSON dump sometimes holds one synonym as a bare string; iterating it
    # per character would index single letters as ontology names.
    names = [synonyms] if isinstance(synonyms, str) else list(synonyms)
    return {
        "curie": curie.strip(),
        "label": label.strip(),
        "synonyms": [str(item).strip() for item in names if str(item).strip()],
        "ontology": ontology.strip(),
        "entity_type": entity_type.strip(),
        "organism": organism.strip(),
    }


def _read_json(path: Path) -> list[dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValidationError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("terms"), list):
        raise ValidationError(f"{path} must be an object with a 'terms' list")
    terms: list[dict[str, Any]] = []
    for entry in raw["terms"]:
        if not isinstance(entry, dict):
            raise ValidationError(f"{path}: every term must be an object")
        terms.append(
            _term(
                curie=str(entry.get("curie") or ""),
                label=str(entry.get("label") or ""),
                synonyms=entry.get("synonyms") or (),
                ontology=str(entry.get("ontology") or raw.get("ontology") or ""),
                entity_type=str(entry.get("entity_type") or ""),
                organism=str(entry.get("organism") or ""),
            )
        )
    return terms


def _read_tsv(path: Path) -> list[dict[str, Any]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return []
    columns = lines[0].split("\t")
    required = {"curie", "label"}
    if not required <= set(columns):
        raise ValidationError(f"{path}: the header needs at least curie and label columns")
    index = {name: position for position, name in enumerate(columns)}
    terms: list[dict[str, Any]] = []
    for number, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) != len(columns):
            raise ValidationError(
                f"{path}:{number} has {len(fields)} fields; the header has {len(columns)}"
                " (quote or escape tabs inside a field)"
            )
        terms.append(
            _term(
                curie=fields[index["curie"]],
                label=fields[index["label"]],
                synonyms=(fields[index["synonyms"]] if "synonyms" in index else "").split(";"),
                ontology=(fields[index["ontology"]] if "ontology" in index else path.stem),
                entity_type=fields[index["entity_type"]] if "entity_type" in index else "",
                organism=fields[index["organism"]] if "organism" in index else "",
            )
        )
    return terms


def _read_obo(path: Path) -> list[dict[str, Any]]:
    ontology = path.stem
    terms: list[dict[str, Any]] = []
    stanza: dict[str, Any] | None = None
    synonyms: list[str] = []
    obsolete = False

    def flush() -> None:
        nonlocal stanza, synonyms, obsolete
        if stanza is not None and not obsolete:
            terms.append(
                _term(
                    curie=stanza["id"],
                    label=stanza["name"],
                    synonyms=synonyms,
                    ontology=ontology,
                    entity_type="",
                    organism="",
                )
            )
        stanza, synonyms, obsolete = None, [], False

    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("[") and line.strip().endswith("]"):
            flush()
            stanza = {"id": "", "name": ""} if line.strip() == "[Term]" else None
            continue
        if stanza is None:
            if line.startswith("ontology:"):
                ontology = line.split(":", 1)[1].strip()
            continue
        if not line.strip():
            flush()
            continue
        if line.startswith("id:"):
            stanza["id"] = line.split(":", 1)[1].strip()
        elif line.startswith("name:"):
            stanza["name"] = line.split(":", 1)[1].strip()
        elif line.startswith("is_obsolete: true"):
            obsolete = True
        else:
            match = _OBO_SYNONYM.match(line)
            if match is not None:
                synonyms.append(match.group(1))
    flush()
    return terms


_READERS = {".json": _read_json, ".tsv": _read_tsv, ".obo": _read_obo}


def _read_source(path: Path) -> list[dict[str, Any]]:
    reader = _READERS.get(path.suffix.lower())
    if reader is None:
        raise ValidationError(
            f"unsupported ontology source {path.suffix!r}: expected one of"
            f" {', '.join(sorted(_READERS))}"
        )
    if not path.is_file():
        raise ValidationError(f"ontology source {path} does not exist")
    return reader(path)


def _index_rows(terms: Iterable[dict[str, Any]]) -> dict[tuple[str, str], TermRow]:
    """Collapse terms to (form, curie) rows; a label beats a synonym."""
    rows: dict[tuple[str, str], TermRow] = {}
    for term in terms:
        curie = term["curie"]
        label = term["label"]
        if not curie or ":" not in curie:
            raise ValidationError(f"term has no CURIE: {term!r}")
        if not label:
            raise ValidationError(f"term {curie} has no label")
        names: list[tuple[str, bool]] = [(label, False)]
        names.extend((synonym, True) for synonym in term["synonyms"])
        for name, synonym in names:
            form = match_form(name)
            if not form:
                continue
            candidate: TermRow = {
                "form": form,
                "label": label,
                "curie": curie,
                "ontology": term["ontology"],
                "entity_type": term["entity_type"],
                "organism": term["organism"],
                "synonym": 1 if synonym else 0,
            }
            existing = rows.get((form, curie))
            if existing is None or (existing["synonym"] and not synonym):
                rows[(form, curie)] = candidate
    return rows


def _write_index(
    path: Path, rows: Mapping[tuple[str, str], TermRow], sources: Sequence[Path]
) -> None:
    """Write one index file in a single transaction."""
    with write_ontology(path) as connection:
        connection.executemany(
            "INSERT OR REPLACE INTO ontology_terms"
            " (form, label, curie, ontology, entity_type, organism, synonym)"
            " VALUES (:form, :label, :curie, :ontology, :entity_type, :organism, :synonym)",
            rows.values(),
        )
        connection.executemany(
            "INSERT OR REPLACE INTO ontology_meta (key, value) VALUES (?, ?)",
            [
                ("built_at", _now()),
                ("sources", json.dumps([str(Path(item)) for item in sources])),
            ],
        )
        connection.commit()


def build_ontology(sources: Sequence[Path], out_path: Path) -> BuildReport:
    """Read every source and write one index atomically; refuse an empty result."""
    collected: list[dict[str, Any]] = []
    for source in sources:
        collected.extend(_read_source(Path(source)))
    rows = _index_rows(collected)
    if not rows:
        raise ValidationError("no terms were read from the given sources")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    handle, partial_name = tempfile.mkstemp(
        prefix=out_path.name + ".", suffix=".partial", dir=out_path.parent
    )
    os.close(handle)
    partial = Path(partial_name)
    try:
        _write_index(partial, rows, sources)
        partial.replace(out_path)
    finally:
        partial.unlink(missing_ok=True)
    curies = {row["curie"] for row in rows.values()}
    return BuildReport(
        path=out_path,
        terms=len(rows),
        curies=len(curies),
        ontologies=tuple(sorted({row["ontology"] for row in rows.values() if row["ontology"]})),
        sources=tuple(str(Path(item)) for item in sources),
    )

"""Offline, licence-checked corpora for the bench harness.

Every corpus lives in bench/corpora/manifest.json with the digests of its
inputs.  ensure_corpus materialises it under a cache directory (.bench-cache
by default), verifies every digest and rebuilds the derived artefacts through
the checked-in builders, so a clean clone needs no network, no /tmp and no key.

Usage:
  uv run python -m bench.corpora.loader --check all
  uv run python -m bench.corpora.loader --check golden_8 --cache /tmp/corpora
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = Path(__file__).resolve().parent / "manifest.json"
DEFAULT_CACHE = ROOT / ".bench-cache"


class CorpusError(RuntimeError):
    """A corpus is missing, corrupted or does not match its manifest."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def manifest() -> dict[str, Any]:
    try:
        data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:  # pragma: no cover - repository invariant
        raise CorpusError(f"manifest is missing: {MANIFEST_PATH}") from exc
    if data.get("format_version") != 1:
        raise CorpusError(f"unsupported manifest format: {data.get('format_version')!r}")
    if not data.get("corpora"):
        raise CorpusError("manifest has no corpora")
    return data


def entry(corpus_id: str) -> dict[str, Any]:
    corpora = manifest()["corpora"]
    if corpus_id not in corpora:
        raise CorpusError(f"unknown corpus {corpus_id!r}; known: {', '.join(sorted(corpora))}")
    return corpora[corpus_id]


def inputs_digest(inputs: list[dict[str, str]]) -> tuple[str, int]:
    lines: list[str] = []
    for item in inputs:
        path = ROOT / item["path"]
        if item["kind"] == "file":
            if not path.is_file():
                raise CorpusError(f"manifest input is missing: {item['path']}")
            lines.append(f"{item['path']}\t{sha256_file(path)}")
            continue
        if not path.is_dir():
            raise CorpusError(f"manifest input is missing: {item['path']}")
        for child in sorted(path.rglob("*")):
            # Prompts are regenerated from the corpus and are gitignored; hashing
            # them would make the corpus digest depend on this machine's history
            # instead of the checked-in inputs.
            if (
                child.is_file()
                and "__pycache__" not in child.parts
                and not child.name.endswith(".prompt.md")
            ):
                lines.append(f"{child.relative_to(ROOT)}\t{sha256_file(child)}")
    return sha256_bytes("\n".join(sorted(lines)).encode("utf-8")), len(lines)


def spec_digest(spec: dict[str, Any]) -> str:
    return sha256_bytes(json.dumps(spec, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def _write_marker(target: Path, payload: dict[str, Any]) -> None:
    target.mkdir(parents=True, exist_ok=True)
    (target / ".corpus.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _read_marker(target: Path) -> dict[str, Any] | None:
    path = target / ".corpus.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def _run(args: list[str]) -> str:
    result = subprocess.run(
        [sys.executable, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise CorpusError(f"builder failed ({' '.join(args)}):\n{result.stdout}\n{result.stderr}")
    return result.stdout


def _unpack_gzip(source: Path, destination: Path, expected_sha: str) -> bytes:
    compressed = source.read_bytes()
    digest = sha256_bytes(compressed)
    if digest != expected_sha:
        raise CorpusError(f"{source.name}: gzip digest {digest} != manifest {expected_sha}")
    raw = gzip.decompress(compressed)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(raw)
    return raw


def _build_golden_8(corpus_id: str, spec: dict[str, Any], target: Path) -> dict[str, Any]:
    base = Path(__file__).resolve().parent / "golden_8"
    cache = target / "cache"
    for item in spec["texts"]:
        raw = _unpack_gzip(
            base / item["text_file"], cache / f"{item['case']}.full.xml", item["gzip_sha256"]
        )
        if sha256_bytes(raw) != item["raw_sha256"]:
            raise CorpusError(f"{item['pmcid']}: raw digest differs from the manifest")
        if len(raw) != item["raw_bytes"]:
            raise CorpusError(f"{item['pmcid']}: size differs from the manifest")
    db = target / spec["build"]["db_name"]
    db.unlink(missing_ok=True)
    shutil.rmtree(Path(f"{db}.artifacts"), ignore_errors=True)
    _run(["bench/golden/real/rebuild_db.py", "--db", str(db), "--cache", str(cache)])
    _run(["bench/golden/real/verify.py", "--db", str(db)])
    with sqlite3.connect(db) as conn:
        papers = conn.execute(
            "SELECT COUNT(*) FROM corpus_entities WHERE kind = 'paper'"
        ).fetchone()[0]
    expected = spec["expect"]
    if papers != expected["papers"]:
        raise CorpusError(f"golden_8: {papers} papers, expected {expected['papers']}")
    return {"papers": papers, "verified_quotes": expected["verified_quotes"], "db": str(db)}


def _build_conflict(corpus_id: str, spec: dict[str, Any], target: Path) -> dict[str, Any]:
    digest, count = inputs_digest(spec["inputs"])
    if digest != spec["inputs_digest"]:
        raise CorpusError(
            f"conflict_v1: inputs digest {digest} != manifest {spec['inputs_digest']}"
        )
    db = target / spec["build"]["db_name"]
    for leftover in (db, Path(f"{db}-wal"), Path(f"{db}-shm"), Path(f"{db}-journal")):
        leftover.unlink(missing_ok=True)
    built = json.loads(
        _run(["bench/conflict/rebuild_corpus.py", "--out", str(db)]).strip().splitlines()[-1]
    )
    papers = int(built["papers"])
    claims = int(built["claims"])
    mentions = int(built["mentions"])
    synthetic = int(built["synthetic_offsets"])
    sidecar = db.with_name("synthetic_offsets.json")
    if not sidecar.is_file():
        raise CorpusError("conflict_v1: synthetic_offsets.json is missing")
    if json.loads(sidecar.read_text(encoding="utf-8"))["count"] != synthetic:
        raise CorpusError("conflict_v1: synthetic offsets sidecar disagrees with the build")
    expected = spec["expect"]
    for label, actual, want in (
        ("papers", papers, expected["papers"]),
        ("claims", claims, expected["claims"]),
        ("mentions", mentions, expected["mentions"]),
    ):
        if actual != want:
            raise CorpusError(f"conflict_v1: {label} {actual} != expected {want}")
    if synthetic != expected["synthetic_offsets"]:
        raise CorpusError(
            f"conflict_v1: {synthetic} synthetic offsets != expected {expected['synthetic_offsets']}"
        )
    out = _run(["bench/conflict/check.py", "--db", str(db), "--json"])
    payload = json.loads(out)
    for key in ("gold_pairs", "reported_paper_pairs", "extra", "missing"):
        if payload.get(key) != expected[key]:
            raise CorpusError(f"conflict_v1: {key} {payload.get(key)} != expected {expected[key]}")
    if abs(float(payload.get("recall", -1)) - float(expected["recall"])) > 1e-6:
        raise CorpusError(
            f"conflict_v1: recall {payload.get('recall')} != expected {expected['recall']}"
        )
    return {
        "papers": papers,
        "claims": claims,
        "mentions": mentions,
        "recall": payload["recall"],
        "gold_pairs": payload["gold_pairs"],
        "inputs_files": count,
        "db": str(db),
    }


def _build_audit_bundle(corpus_id: str, spec: dict[str, Any], target: Path) -> dict[str, Any]:
    from bench.corpora.audit_builder import build

    return build(corpus_id, spec, target, manifest())


def _build_human_sr(corpus_id: str, spec: dict[str, Any], target: Path) -> dict[str, Any]:
    base = Path(__file__).resolve().parent / "human_sr"
    shutil.rmtree(target, ignore_errors=True)
    texts = target / "texts"
    texts.mkdir(parents=True, exist_ok=True)
    for item in spec["texts"]:
        raw = _unpack_gzip(
            base / item["text_file"], texts / Path(item["text_file"]).name, item["gzip_sha256"]
        )
        if sha256_bytes(raw) != item["raw_sha256"]:
            raise CorpusError(f"{item['text_file']}: raw digest differs from the manifest")
    truth = json.loads((base / spec["ground_truth"]).read_text(encoding="utf-8"))
    primaries = {item["pmcid"] for item in spec["texts"] if item["role"] == "primary"}
    expected = spec["expect"]
    if len(primaries) != expected["primaries"]:
        raise CorpusError(
            f"human_sr_v1: {len(primaries)} primaries, expected {expected['primaries']}"
        )
    if len(spec["texts"]) != expected["texts"]:
        raise CorpusError(f"human_sr_v1: {len(spec['texts'])} texts, expected {expected['texts']}")
    rows = truth.get("rows") or []
    if len(rows) != expected["rows"]:
        raise CorpusError(
            f"human_sr_v1: {len(rows)} ground-truth rows, expected {expected['rows']}"
        )
    for row in rows:
        pmcid = row.get("pmcid")
        if pmcid is not None and pmcid not in primaries:
            raise CorpusError(f"human_sr_v1: row {row.get('study')!r} points outside the primaries")
        if pmcid is None and row.get("text_available"):
            raise CorpusError(
                f"human_sr_v1: row {row.get('study')!r} claims a text it does not have"
            )
    return {
        "review": truth.get("review", {}).get("pmcid"),
        "primaries": len(primaries),
        "rows": len(rows),
        "texts": len(spec["texts"]),
        "target_primaries": spec.get("target_primaries", ""),
    }


BUILDERS = {
    "jats_bundle": _build_golden_8,
    "derived_sqlite": _build_conflict,
    "human_review_bundle": _build_human_sr,
    "audit_bundle": _build_audit_bundle,
}


def _counts(db: Path, expected: dict[str, int]) -> bool:
    """Cheap sanity check of a derived SQLite: entity counts match the manifest.

    The derived database is not byte-reproducible: entity ids are random per
    build, so a digest cannot be stored.  Counts plus the inputs digest catch a
    truncated or tampered cache; the gate path (check_corpus) rebuilds anyway.
    """
    if not db.is_file():
        return False
    conn = sqlite3.connect(db)
    try:
        for kind, want in expected.items():
            got = conn.execute(
                "SELECT COUNT(*) FROM corpus_entities WHERE kind = ?", (kind,)
            ).fetchone()[0]
            if got != want:
                return False
    except sqlite3.DatabaseError:
        return False
    finally:
        conn.close()
    return True


def _cache_is_valid(corpus_id: str, spec: dict[str, Any], target: Path) -> bool:
    """Check that a cached corpus still matches the manifest and its inputs."""
    marker = _read_marker(target)
    if not marker:
        return False
    if marker.get("manifest_updated") != manifest()["updated"]:
        return False
    if marker.get("spec_digest") != spec_digest(spec):
        return False
    kind = spec["kind"]
    if kind == "jats_bundle":
        if not all(
            (target / "cache" / f"{item['case']}.full.xml").is_file() for item in spec["texts"]
        ):
            return False
        return _counts(target / spec["build"]["db_name"], {"paper": spec["expect"]["papers"]})
    if kind == "derived_sqlite":
        digest, _count = inputs_digest(spec["inputs"])
        if digest != spec["inputs_digest"]:
            return False
        db = target / spec["build"]["db_name"]
        if not db.with_name("synthetic_offsets.json").is_file():
            return False
        return _counts(
            db,
            {
                "paper": spec["expect"]["papers"],
                "claim": spec["expect"]["claims"],
            },
        )
    if kind == "human_review_bundle":
        return all(
            (target / "texts" / Path(item["text_file"]).name).is_file() for item in spec["texts"]
        )
    if kind == "audit_bundle":
        from bench.corpora.audit_builder import cache_is_valid

        return cache_is_valid(spec, target)
    return False


def ensure_corpus(
    corpus_id: str,
    cache_dir: Path | str = DEFAULT_CACHE,
    *,
    force: bool = False,
) -> Path:
    """Materialise and verify one corpus; return its directory under cache_dir."""
    spec = entry(corpus_id)
    target = Path(cache_dir) / corpus_id
    builder = BUILDERS[spec["kind"]]
    if not force and _cache_is_valid(corpus_id, spec, target):
        return target
    details = builder(corpus_id, spec, target)
    _write_marker(
        target,
        {
            "corpus_id": corpus_id,
            "kind": spec["kind"],
            "manifest_updated": manifest()["updated"],
            "spec_digest": spec_digest(spec),
            "details": details,
        },
    )
    return target


def check_corpus(corpus_id: str, cache_dir: Path | str = DEFAULT_CACHE) -> dict[str, Any]:
    """Rebuild, verify and report one corpus (the gate path: never trusts a marker)."""
    target = ensure_corpus(corpus_id, cache_dir, force=True)
    marker = _read_marker(target) or {}
    details = dict(marker.get("details") or {})
    details["corpus_id"] = corpus_id
    details["path"] = str(target)
    return details


def check_all(cache_dir: Path | str = DEFAULT_CACHE) -> list[dict[str, Any]]:
    return [check_corpus(corpus_id, cache_dir) for corpus_id in manifest()["corpora"]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", nargs="+", default=["all"], help="corpus ids or all")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--force", action="store_true", help="rebuild even if a marker exists")
    args = parser.parse_args(argv)

    ids = sorted(manifest()["corpora"]) if args.check == ["all"] else args.check
    reports = []
    for corpus_id in ids:
        if args.force:
            ensure_corpus(corpus_id, args.cache, force=True)
        reports.append(check_corpus(corpus_id, args.cache))
    print(json.dumps({"corpora": reports}, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

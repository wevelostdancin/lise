"""The bench corpora and the generated scorecard stay reproducible offline."""

from __future__ import annotations

import gzip
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bench.corpora import loader  # noqa: E402


def _manifest() -> dict:
    return json.loads((ROOT / "bench" / "corpora" / "manifest.json").read_text(encoding="utf-8"))


def test_manifest_shape() -> None:
    data = _manifest()
    assert data["format_version"] == 1
    corpora = data["corpora"]
    assert {"golden_8", "conflict_v1", "human_sr_v1"} <= set(corpora)
    for corpus_id, spec in corpora.items():
        assert spec["kind"], corpus_id
        assert spec["build"]["db_name"], corpus_id
        assert spec["expect"], corpus_id


def test_golden_texts_match_digests() -> None:
    spec = _manifest()["corpora"]["golden_8"]
    base = ROOT / "bench" / "corpora" / "golden_8"
    assert len(spec["texts"]) == spec["expect"]["papers"] == 8
    for item in spec["texts"]:
        compressed = (base / item["text_file"]).read_bytes()
        assert hashlib.sha256(compressed).hexdigest() == item["gzip_sha256"]
        raw = gzip.decompress(compressed)
        assert hashlib.sha256(raw).hexdigest() == item["raw_sha256"]
        assert len(raw) == item["raw_bytes"]
        assert item["license"] == "cc by"
        assert item["allowed_use"] == "open"


def test_conflict_inputs_are_unchanged() -> None:
    spec = _manifest()["corpora"]["conflict_v1"]
    digest, count = loader.inputs_digest(spec["inputs"])
    assert digest == spec["inputs_digest"]
    assert count == spec["inputs_files"]


def test_scorecard_matches_receipts() -> None:
    result = subprocess.run(
        [sys.executable, "bench/build_scorecard.py", "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_golden_corpus_rebuilds_offline(tmp_path: Path) -> None:
    report = loader.check_corpus("golden_8", tmp_path)
    assert report["papers"] == 8
    assert report["verified_quotes"] == 35
    assert Path(report["db"]).is_file()


def test_conflict_corpus_rebuilds_offline(tmp_path: Path) -> None:
    report = loader.check_corpus("conflict_v1", tmp_path)
    assert report["papers"] == 49
    assert report["claims"] == 805
    assert report["gold_pairs"] == 32
    assert abs(float(report["recall"]) - 0.281) < 1e-6


def test_human_sr_corpus_rebuilds_offline(tmp_path: Path) -> None:
    report = loader.check_corpus("human_sr_v1", tmp_path)
    assert report["review"] == "PMC4861343"
    assert report["rows"] == 12
    assert report["primaries"] == 7
    assert report["target_primaries"] == "10-15"


def test_corrupted_input_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "bad.xml.gz"
    source.write_bytes(b"not a gzip, let alone a JATS article")
    with pytest.raises(loader.CorpusError):
        loader._unpack_gzip(source, tmp_path / "out.xml", "0" * 64)


def test_stale_marker_triggers_rebuild(tmp_path: Path) -> None:
    loader.ensure_corpus("golden_8", tmp_path)
    marker = tmp_path / "golden_8" / ".corpus.json"
    data = json.loads(marker.read_text(encoding="utf-8"))
    data["spec_digest"] = "stale"
    marker.write_text(json.dumps(data), encoding="utf-8")
    assert not loader._cache_is_valid("golden_8", loader.entry("golden_8"), tmp_path / "golden_8")
    loader.ensure_corpus("golden_8", tmp_path)
    fresh = json.loads(marker.read_text(encoding="utf-8"))
    assert fresh["spec_digest"] != "stale"


def test_tampered_derived_corpus_is_rebuilt(tmp_path: Path) -> None:
    loader.ensure_corpus("conflict_v1", tmp_path)
    db = tmp_path / "conflict_v1" / "conflict.db"
    import sqlite3

    with sqlite3.connect(db) as conn:
        conn.execute("DELETE FROM corpus_entities WHERE kind = 'claim'")
        conn.commit()
    assert not loader._cache_is_valid(
        "conflict_v1", loader.entry("conflict_v1"), tmp_path / "conflict_v1"
    )
    loader.ensure_corpus("conflict_v1", tmp_path)
    with sqlite3.connect(db) as conn:
        claims = conn.execute(
            "SELECT COUNT(*) FROM corpus_entities WHERE kind = 'claim'"
        ).fetchone()[0]
    assert claims == 805


def test_unknown_corpus_is_rejected() -> None:
    with pytest.raises(loader.CorpusError):
        loader.entry("nope")

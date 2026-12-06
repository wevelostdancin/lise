"""SOURCES.json is an honest manifest: every frozen byte is listed and hashed."""

from __future__ import annotations

import hashlib
import json

from lise_bio.models import LICENSE_ALLOWLIST
from lise_bio.transport import fixture_root


def test_sources_lists_every_fixture_and_no_extras() -> None:
    root = fixture_root()
    manifest = json.loads((root / "SOURCES.json").read_text(encoding="utf-8"))
    listed = set(manifest["fixtures"])
    on_disk = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.json")
        if path.name != "SOURCES.json"
    }
    assert listed == on_disk
    assert len(listed) == 6


def test_every_fixture_hash_matches_its_bytes() -> None:
    root = fixture_root()
    manifest = json.loads((root / "SOURCES.json").read_text(encoding="utf-8"))
    for name, entry in manifest["fixtures"].items():
        raw = (root / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == entry["sha256"]
        assert entry["license"] in LICENSE_ALLOWLIST
        assert len(entry["upstream_sha256"]) == 64
        assert entry["upstream_url"].startswith("https://")
        assert entry["license_terms"].startswith("https://")
        assert entry["note"].strip()


def test_envelopes_match_their_manifest_entries() -> None:
    root = fixture_root()
    manifest = json.loads((root / "SOURCES.json").read_text(encoding="utf-8"))
    for name, entry in manifest["fixtures"].items():
        envelope = json.loads((root / name).read_bytes())
        assert envelope["source_db"] == name.split("/", 1)[0]
        assert envelope["record_uri"] == entry["upstream_url"]
        assert envelope["license"] == entry["license"]
        assert envelope["source_release"] == entry["source_release"]
        assert envelope["upstream_sha256"] == entry["upstream_sha256"]
        assert envelope["fetched_at"] == entry["fetched_at"]

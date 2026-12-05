"""Knowledge packs: a deterministic, verifiable archive of a checked corpus."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest

from lise.artifacts import InMemoryArtifactStore, sha256_of
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper, StudyContext
from lise.packs import FORMAT_VERSION, PackManifest, export_pack, verify_pack
from lise.service import attach_claim, attach_context, attach_paper

TEXT = (
    "The ketogenic diet was compared with standard chow.\n"
    "KD reduced tumour volume at day 20 (p=0.01).\n"
    "The vehicle arm grew faster.\n"
)
CLOSED_TEXT = "A closed article.\nIt reported a smaller effect.\n"


def _offset(text: str, quote: str) -> tuple[int, int]:
    start = text.index(quote)
    return start, start + len(quote)


def _corpus(tmp_path: Path) -> tuple[SqliteKernel, InMemoryArtifactStore, dict[str, str]]:
    artifacts = InMemoryArtifactStore()
    kernel = SqliteKernel(tmp_path / "source.db")
    kernel.corpus().add_topic(
        "t1", title="Keto", question="Does KD slow tumours?", created_at="2026-01-01T00:00:00Z"
    )
    paper_id = attach_paper(
        kernel,
        Paper(
            title="Keto",
            authors=("A",),
            year=2020,
            doi="10.1000/pack-1",
            license="cc-by-4.0",
            allowed_use="open",
        ),
        session_id="s1",
        topic_id="t1",
        artifact_store=artifacts,
        artifact_text=TEXT,
    )
    closed_id = attach_paper(
        kernel,
        Paper(
            title="Closed",
            authors=("B",),
            year=2021,
            doi="10.1000/pack-2",
            license="all rights reserved",
            allowed_use="unknown",
        ),
        session_id="s1",
        topic_id="t1",
        artifact_store=artifacts,
        artifact_text=CLOSED_TEXT,
    )
    context_quote = "The ketogenic diet was compared with standard chow."
    context_id = attach_context(
        kernel,
        StudyContext(
            paper_id=paper_id,
            name="arm_kd",
            system="mouse, C57BL/6",
            study_type="in vivo",
            intervention="ketogenic diet",
            locator="Methods",
            quote=context_quote,
            quote_offsets=_offset(TEXT, context_quote),
        ),
        session_id="s1",
        topic_id="t1",
        artifact_store=artifacts,
    )
    claim_quote = "KD reduced tumour volume at day 20"
    claim_id = attach_claim(
        kernel,
        Claim(
            text="KD reduced tumour volume at day 20.",
            paper_id=paper_id,
            locator="Results",
            quote=claim_quote,
            quote_offsets=_offset(TEXT, claim_quote),
            citation_token="[keto2020]",
            context_id=context_id,
            facets={"direction": "decrease", "outcome_class": "tumor_burden"},
        ),
        session_id="s1",
        topic_id="t1",
        artifact_store=artifacts,
    )
    closed_claim = "It reported a smaller effect."
    closed_claim_id = attach_claim(
        kernel,
        Claim(
            text="The closed article reported a smaller effect.",
            paper_id=closed_id,
            locator="Results",
            quote=closed_claim,
            quote_offsets=_offset(CLOSED_TEXT, closed_claim),
            citation_token="[closed2021]",
        ),
        session_id="s1",
        topic_id="t1",
        artifact_store=artifacts,
    )
    ids = {
        "paper": paper_id,
        "closed_paper": closed_id,
        "claim": claim_id,
        "closed_claim": closed_claim_id,
        "context": context_id,
    }
    return kernel, artifacts, ids


def _members(pack_path: Path) -> dict[str, bytes]:
    with tarfile.open(pack_path, "r:gz") as archive:
        return {
            member.name: archive.extractfile(member).read()  # type: ignore[union-attr]
            for member in archive.getmembers()
            if member.isfile()
        }


def test_export_writes_a_versioned_manifest(tmp_path: Path) -> None:
    kernel, artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    manifest = export_pack(kernel, out, artifact_store=artifacts)

    assert isinstance(manifest, PackManifest)
    assert manifest.format_version == FORMAT_VERSION == "lise.pack/1"
    assert manifest.domain == "biomed"
    assert len(manifest.merkle_sha256) == 64
    assert manifest.created_at.endswith("Z")
    assert out.is_file()
    assert manifest.counts["paper"] == 2
    assert manifest.counts["claim"] == 2
    assert manifest.counts["context"] == 1
    assert manifest.licenses["cc-by-4.0"] == 1
    kernel.close()


def test_export_ships_only_open_artifacts(tmp_path: Path) -> None:
    kernel, artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    manifest = export_pack(kernel, out, artifact_store=artifacts)
    members = _members(out)
    open_sha = sha256_of(TEXT)
    closed_sha = sha256_of(CLOSED_TEXT)
    assert f"artifacts/{open_sha}.txt" in members
    assert f"artifacts/{closed_sha}.txt" not in members
    assert members[f"artifacts/{open_sha}.txt"].decode() == TEXT
    assert manifest.counts["artifacts"] == 1
    kernel.close()


def test_export_is_canonical_and_reproducible(tmp_path: Path) -> None:
    kernel, artifacts, _ids = _corpus(tmp_path)
    first = export_pack(kernel, tmp_path / "a.tar.gz", artifact_store=artifacts)
    second = export_pack(kernel, tmp_path / "b.tar.gz", artifact_store=artifacts)
    assert first.merkle_sha256 == second.merkle_sha256
    members = _members(tmp_path / "a.tar.gz")
    entities = [json.loads(line) for line in members["entities.jsonl"].decode().splitlines()]
    ids_written = [row["id"] for row in entities]
    assert ids_written == sorted(ids_written)
    for row in entities:
        assert set(row) >= {"id", "kind", "topic_id", "session_id", "created_at", "payload"}
        assert json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":")) in (
            members["entities.jsonl"].decode()
        )
    kernel.close()


def test_export_scoped_to_a_topic_skips_other_entities(tmp_path: Path) -> None:
    kernel, artifacts, _ids = _corpus(tmp_path)
    other = attach_paper(
        kernel,
        Paper(title="Other", authors=("C",), year=2022, doi="10.1000/other"),
        session_id="s2",
        topic_id="t2",
        artifact_text="Other text.\n",
        artifact_store=artifacts,
    )
    manifest = export_pack(kernel, tmp_path / "t1.tar.gz", topic_id="t1", artifact_store=artifacts)
    members = _members(tmp_path / "t1.tar.gz")
    exported = {json.loads(line)["id"] for line in members["entities.jsonl"].decode().splitlines()}
    assert other not in exported
    assert manifest.counts["paper"] == 2
    kernel.close()


def test_verify_accepts_an_intact_pack(tmp_path: Path) -> None:
    kernel, artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(kernel, out, artifact_store=artifacts)
    verification = verify_pack(out)
    assert verification.valid is True
    assert verification.problems == ()
    assert verification.manifest.merkle_sha256
    kernel.close()


def test_verify_detects_a_one_byte_change(tmp_path: Path) -> None:
    kernel, artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(kernel, out, artifact_store=artifacts)
    kernel.close()
    tampered = tmp_path / "tampered.tar.gz"
    with tarfile.open(out, "r:gz") as archive:
        members = {
            member.name: archive.extractfile(member).read() for member in archive.getmembers()
        }
    line = members["entities.jsonl"].split(b"\n", 1)[0]
    members["entities.jsonl"] = line[:-2] + b"X" + members["entities.jsonl"][len(line) - 1 :]
    with tarfile.open(tampered, "w:gz") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    verification = verify_pack(tampered)
    assert verification.valid is False
    assert any("merkle" in problem for problem in verification.problems)


def test_verify_requires_artifacts_when_asked(tmp_path: Path) -> None:
    kernel, artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(kernel, out, artifact_store=artifacts)
    kernel.close()
    with pytest.raises(Exception, match="artifact"):
        verify_pack(out, require_artifacts=True).raise_if_invalid()

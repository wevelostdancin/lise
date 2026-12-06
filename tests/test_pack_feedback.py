"""Pack members: feedback travels in canonical order and restores idempotently."""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

from lise.artifacts import InMemoryArtifactStore
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper
from lise.packs import (
    FORMAT_VERSION,
    _merkle,
    _write_archive,
    export_pack,
    import_pack,
    verify_pack,
)
from lise.service import attach_claim, attach_paper, list_feedback, record_feedback

TEXT = "KD reduced tumour volume at day 20.\nThe vehicle arm grew faster.\n"
QUOTE_A = "KD reduced tumour volume at day 20"
QUOTE_B = "The vehicle arm grew faster"


def _corpus(tmp_path: Path) -> tuple[SqliteKernel, InMemoryArtifactStore, str, str]:
    artifacts = InMemoryArtifactStore()
    kernel = SqliteKernel(tmp_path / "source.db")
    paper_id = attach_paper(
        kernel,
        Paper(
            title="Feedback pack",
            authors=("A",),
            year=2020,
            doi="10.1000/feedback-pack",
            license="cc-by-4.0",
            allowed_use="open",
        ),
        session_id="pack",
        artifact_store=artifacts,
        artifact_text=TEXT,
    )
    claims = []
    for quote in (QUOTE_A, QUOTE_B):
        start = TEXT.index(quote)
        claims.append(
            attach_claim(
                kernel,
                Claim(
                    text=quote + ".",
                    paper_id=paper_id,
                    locator="Results",
                    quote=quote,
                    quote_offsets=(start, start + len(quote)),
                    facets={"direction": "decrease", "outcome_class": "tumor_burden"},
                ),
                session_id="pack",
                artifact_store=artifacts,
            )
        )
    return kernel, artifacts, claims[0], claims[1]


def _members(pack_path: Path) -> dict[str, bytes]:
    with tarfile.open(pack_path, "r:gz") as archive:
        return {
            member.name: archive.extractfile(member).read()  # type: ignore[union-attr]
            for member in archive.getmembers()
            if member.isfile()
        }


def _legacy_pack(pack_path: Path, out_path: Path) -> None:
    """Rewrite a v3 pack as a genuine v2 pack: no feedback member or count."""
    members = _members(pack_path)
    members.pop("feedback.jsonl")
    manifest = json.loads(members["manifest.json"])
    manifest["format_version"] = "lise.pack/2"
    manifest["counts"].pop("feedback", None)
    manifest["merkle_sha256"] = _merkle(
        {name: data for name, data in members.items() if name != "manifest.json"}
    )
    members["manifest.json"] = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    _write_archive(out_path, members)


def test_export_carries_feedback_in_canonical_order(tmp_path: Path) -> None:
    source, artifacts, first, second = _corpus(tmp_path)
    record_feedback(source, first, "wrong", note="bad facet")
    record_feedback(source, second, "ok")
    record_feedback(source, first, "quote_mismatch")
    out = tmp_path / "feedback.lise-pack.tar.gz"
    manifest = export_pack(source, out, artifact_store=artifacts)

    assert FORMAT_VERSION == "lise.pack/3"
    assert manifest.format_version == FORMAT_VERSION
    assert manifest.counts["feedback"] == 3
    members = _members(out)
    assert "feedback.jsonl" in members
    lines = members["feedback.jsonl"].decode("utf-8").splitlines()
    rows = [json.loads(line) for line in lines]
    assert len(rows) == 3
    assert [row["verdict"] for row in rows] == ["wrong", "ok", "quote_mismatch"]
    assert [(row["created_at"], row["id"]) for row in rows] == sorted(
        (row["created_at"], row["id"]) for row in rows
    )
    for line in lines:
        assert (
            json.dumps(json.loads(line), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            == line
        )
    assert verify_pack(out, artifact_store=artifacts).valid
    source.close()


def test_merkle_covers_feedback_rows(tmp_path: Path) -> None:
    source, artifacts, first, _second = _corpus(tmp_path)
    without = export_pack(source, tmp_path / "without.tar.gz", artifact_store=artifacts)
    record_feedback(source, first, "wrong")
    with_feedback = export_pack(source, tmp_path / "with.tar.gz", artifact_store=artifacts)
    assert without.merkle_sha256 != with_feedback.merkle_sha256

    members = _members(tmp_path / "with.tar.gz")
    rows = [json.loads(line) for line in members["feedback.jsonl"].decode().splitlines()]
    rows[0]["verdict"] = "ok"
    members["feedback.jsonl"] = (
        "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n" for row in rows)
    ).encode("utf-8")
    manifest = json.loads(members["manifest.json"])
    members["manifest.json"] = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    tampered = tmp_path / "tampered.tar.gz"
    _write_archive(tampered, members)
    verification = verify_pack(tampered, artifact_store=artifacts)
    assert not verification.valid
    assert any("merkle mismatch" in problem for problem in verification.problems)
    source.close()


def test_roundtrip_restores_feedback_and_reimport_is_idempotent(tmp_path: Path) -> None:
    source, artifacts, first, second = _corpus(tmp_path)
    record_feedback(source, first, "wrong", note="bad facet")
    record_feedback(source, first, "quote_mismatch")
    record_feedback(source, second, "ok")
    out = tmp_path / "feedback.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()

    with SqliteKernel(tmp_path / "target.db") as target:
        report = import_pack(target, out, artifact_store=artifacts)
        assert report.feedback == 3
        first_rows = list_feedback(target, claim_id=first)
        assert [row.verdict for row in first_rows] == ["wrong", "quote_mismatch"]
        assert [row.note for row in first_rows] == ["bad facet", None]
        assert [row.id for row in list_feedback(target, claim_id=second)]

        again = import_pack(target, out, artifact_store=artifacts)
        assert again.feedback == 0
        assert [row.id for row in list_feedback(target)] == [
            row.id for row in first_rows + list_feedback(target, claim_id=second)
        ]


def test_legacy_v2_pack_without_feedback_still_imports(tmp_path: Path) -> None:
    source, artifacts, first, _second = _corpus(tmp_path)
    record_feedback(source, first, "wrong")
    full = tmp_path / "full.tar.gz"
    export_pack(source, full, artifact_store=artifacts)
    source.close()
    legacy = tmp_path / "legacy.tar.gz"
    _legacy_pack(full, legacy)

    assert verify_pack(legacy).valid
    with SqliteKernel(tmp_path / "legacy-target.db") as target:
        report = import_pack(target, legacy, artifact_store=artifacts)
        assert report.feedback == 0
        assert list_feedback(target, claim_id=first) == []
        assert [entity.id for entity in target.corpus().page(kind="claim")]

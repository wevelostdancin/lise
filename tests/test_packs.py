"""Knowledge packs: a deterministic, verifiable archive of a checked corpus."""

from __future__ import annotations

import io
import json
import tarfile
from collections.abc import Callable
from pathlib import Path

import pytest

from lise.artifacts import FileArtifactStore, InMemoryArtifactStore, sha256_of
from lise.cli import main
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper, StudyContext, ValidationError
from lise.packs import (
    FORMAT_VERSION,
    PackManifest,
    _merkle,
    _write_archive,
    export_pack,
    import_pack,
    verify_pack,
)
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
    assert manifest.format_version == FORMAT_VERSION == "lise.pack/3"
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


# -- import ---------------------------------------------------------------


def _rewrite_pack(original: Path, target: Path, mutate: Callable[[dict[str, bytes]], None]) -> None:
    """Rewrite an archive as a coherent pack: mutate content, then re-hash it."""
    members = _members(original)
    mutate(members)
    manifest = json.loads(members["manifest.json"])
    content = {name: data for name, data in members.items() if name != "manifest.json"}
    manifest["merkle_sha256"] = _merkle(content)
    members["manifest.json"] = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    _write_archive(target, members)


def test_round_trip_preserves_entities_links_and_tokens(tmp_path: Path) -> None:
    source, artifacts, ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    with SqliteKernel(tmp_path / "target.db") as target:
        report = import_pack(target, out, artifact_store=artifacts)
        assert report.imported["paper"] == 2
        assert report.imported["claim"] == 2
        assert report.imported["context"] == 1
        assert report.quotes_checked == 3
        assert report.skipped == {}
        for entity_id in ids.values():
            before = source.corpus().get(entity_id)
            after = target.corpus().get(entity_id)
            assert before is not None and after is not None
            assert after.kind == before.kind
            assert after.topic_id == before.topic_id
            assert after.session_id == before.session_id
            assert after.payload == before.payload
        for entity_id in ids.values():
            assert [
                (link.rel, link.dst_id, link.justification, link.source, link.version)
                for link in target.corpus().links_of(entity_id)
            ] == [
                (link.rel, link.dst_id, link.justification, link.source, link.version)
                for link in source.corpus().links_of(entity_id)
            ]
        assert target.corpus().identifiers_of(ids["paper"]) == source.corpus().identifiers_of(
            ids["paper"]
        )
        assert target.corpus().get_topic("t1") is not None
        source_token = source.corpus().get(ids["claim"]).payload["citation_token"]  # type: ignore[union-attr]
        target_token = target.corpus().get(ids["claim"]).payload["citation_token"]  # type: ignore[union-attr]
        assert target_token == source_token and source_token
        indexed = target.corpus().claim_ids_for_cluster(domain="biomed")
        assert set(indexed) == {ids["claim"], ids["closed_claim"]}
    source.close()


def test_import_is_idempotent(tmp_path: Path) -> None:
    source, artifacts, ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    with SqliteKernel(tmp_path / "target.db") as target:
        first = import_pack(target, out, artifact_store=artifacts)
        count = target.corpus().count()
        second = import_pack(target, out, artifact_store=artifacts)
        assert second.imported == {}
        assert sum(second.skipped.values()) == sum(first.imported.values())
        assert target.corpus().count() == count
        assert len(target.corpus().links_of(ids["claim"])) == len(
            source.corpus().links_of(ids["claim"])
        )
    source.close()


def test_import_rejects_a_tampered_quote_and_leaves_the_db_empty(tmp_path: Path) -> None:
    source, artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()

    def mutate(members: dict[str, bytes]) -> None:
        rows = [json.loads(line) for line in members["entities.jsonl"].decode().splitlines()]
        for row in rows:
            if row["kind"] == "claim":
                row["payload"]["quote"] = row["payload"]["quote"].replace("day 20", "day 21")
        members["entities.jsonl"] = "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
            for row in rows
        ).encode()

    tampered = tmp_path / "tampered.lise-pack.tar.gz"
    _rewrite_pack(out, tampered, mutate)
    assert verify_pack(tampered).valid is True
    with SqliteKernel(tmp_path / "target.db") as target:
        with pytest.raises(ValidationError, match="does not read"):
            import_pack(target, tampered, artifact_store=artifacts)
        assert target.corpus().count() == 0


def test_import_rejects_a_broken_merkle_without_writing(tmp_path: Path) -> None:
    source, artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()

    def mutate(members: dict[str, bytes]) -> None:
        members["entities.jsonl"] += b""

    tampered = tmp_path / "tampered.lise-pack.tar.gz"
    members = _members(out)
    manifest = json.loads(members["manifest.json"])
    manifest["merkle_sha256"] = "0" * 64
    members["manifest.json"] = json.dumps(manifest).encode()
    _write_archive(tampered, members)
    with SqliteKernel(tmp_path / "target.db") as target:
        with pytest.raises(ValidationError, match="merkle"):
            import_pack(target, tampered, artifact_store=artifacts)
        assert target.corpus().count() == 0


def test_import_needs_artifacts_to_verify_quotes(tmp_path: Path) -> None:
    source, _artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out)  # no artifact_store: no full texts travel
    source.close()
    with SqliteKernel(tmp_path / "target.db") as target:
        with pytest.raises(ValidationError, match="cannot be verified"):
            import_pack(target, out)
        assert target.corpus().count() == 0
        report = import_pack(target, out, verify_quotes=False)
        assert report.quotes_checked == 0
        assert report.imported["claim"] == 2


# -- CLI ------------------------------------------------------------------


def _cli_corpus(tmp_path: Path) -> tuple[Path, Path, FileArtifactStore]:
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    db = tmp_path / "source.db"
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(
            kernel,
            Paper(
                title="CLI",
                authors=("A",),
                year=2020,
                doi="10.1000/cli-1",
                license="cc-by-4.0",
                allowed_use="open",
            ),
            session_id="s1",
            artifact_store=artifacts,
            artifact_text=TEXT,
        )
        quote = "KD reduced tumour volume at day 20"
        attach_claim(
            kernel,
            Claim(
                text="KD reduced tumour volume at day 20.",
                paper_id=paper_id,
                locator="Results",
                quote=quote,
                quote_offsets=_offset(TEXT, quote),
                citation_token="[cli2020]",
            ),
            session_id="s1",
            artifact_store=artifacts,
        )
    return db, tmp_path / "target.db", artifacts


def test_cli_pack_export_verify_import(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db, target, artifacts = _cli_corpus(tmp_path)
    out = tmp_path / "cli.lise-pack.tar.gz"
    assert (
        main(
            [
                "pack",
                "export",
                "--db",
                str(db),
                "--out",
                str(out),
                "--artifacts",
                str(artifacts.root),
            ]
        )
        == 0
    )
    assert out.is_file()
    assert main(["pack", "verify", str(out), "--artifacts", str(artifacts.root)]) == 0
    assert (
        main(["pack", "import", "--db", str(target), str(out), "--artifacts", str(artifacts.root)])
        == 0
    )
    with SqliteKernel(target) as kernel:
        assert kernel.corpus().count() == 2
    capsys.readouterr()


# -- import ordering, versioning, robustness ------------------------------


def test_import_preserves_claim_index_domain_and_published_day(tmp_path: Path) -> None:
    artifacts = InMemoryArtifactStore()
    db = tmp_path / "source.db"
    with SqliteKernel(db) as source:
        source.corpus().add_topic(
            "tm",
            title="Materials",
            question="Which alloy?",
            created_at="2026-01-01T00:00:00Z",
            domain="materials",
        )
        paper_id = attach_paper(
            source,
            Paper(
                title="Alloy",
                authors=("A",),
                year=2020,
                doi="10.1000/mat-1",
                published_at="2020-03-01",
                license="cc-by-4.0",
                allowed_use="open",
            ),
            session_id="s1",
            topic_id="tm",
            artifact_store=artifacts,
            artifact_text=TEXT,
        )
        quote = "KD reduced tumour volume at day 20"
        claim_id = attach_claim(
            source,
            Claim(
                text="KD reduced tumour volume at day 20.",
                paper_id=paper_id,
                locator="Results",
                quote=quote,
                quote_offsets=_offset(TEXT, quote),
                facets={"outcome_class": "tumor_burden", "direction": "decrease"},
            ),
            session_id="s1",
            topic_id="tm",
            artifact_store=artifacts,
        )
        out = tmp_path / "materials.lise-pack.tar.gz"
        manifest = export_pack(source, out, topic_id="tm", artifact_store=artifacts)
        assert manifest.domain == "materials"
    with SqliteKernel(tmp_path / "target.db") as target:
        import_pack(target, out, artifact_store=artifacts)
        assert target.corpus().claim_ids_for_cluster(domain="materials") == [claim_id]
        assert target.corpus().claim_ids_for_cluster(
            domain="materials", published_before="2021-01-01"
        ) == [claim_id]
        topic = target.corpus().get_topic("tm")
        assert topic is not None and topic["domain"] == "materials"


def test_import_accepts_a_newer_link_version(tmp_path: Path) -> None:
    source, artifacts, ids = _corpus(tmp_path)
    first = tmp_path / "v1.lise-pack.tar.gz"
    export_pack(source, first, artifact_store=artifacts)
    assert source.corpus().links_of(ids["claim"])[0].version == 1
    source.corpus().link(
        ids["claim"],
        ids["paper"],
        "claim_of",
        justification="reread on a later pass",
        source=ids["paper"],
    )
    second = tmp_path / "v2.lise-pack.tar.gz"
    export_pack(source, second, artifact_store=artifacts)
    source.close()
    with SqliteKernel(tmp_path / "target.db") as target:
        import_pack(target, first, artifact_store=artifacts)
        report = import_pack(target, second, artifact_store=artifacts)
        assert report.links >= 1
        links = [link for link in target.corpus().links_of(ids["claim"]) if link.rel == "claim_of"]
        assert links and links[0].version == 2
        assert links[0].justification == "reread on a later pass"


def test_import_refuses_a_same_id_with_a_different_payload(tmp_path: Path) -> None:
    source, artifacts, ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()

    def mutate(members: dict[str, bytes]) -> None:
        rows = [json.loads(line) for line in members["entities.jsonl"].decode().splitlines()]
        for row in rows:
            if row["id"] == ids["paper"]:
                row["payload"]["title"] = "A different title"
        members["entities.jsonl"] = "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
            for row in rows
        ).encode()

    tampered = tmp_path / "diverged.lise-pack.tar.gz"
    _rewrite_pack(out, tampered, mutate)
    with SqliteKernel(tmp_path / "target.db") as target:
        import_pack(target, out, artifact_store=artifacts)
        with pytest.raises(ValidationError, match="differs"):
            import_pack(target, tampered, artifact_store=artifacts)
        stored = target.corpus().get(ids["paper"])
        assert stored is not None and stored.payload["title"] == "Keto"


def test_verify_reports_malformed_payload_instead_of_raising(tmp_path: Path) -> None:
    source, artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()

    def mutate(members: dict[str, bytes]) -> None:
        rows = [json.loads(line) for line in members["entities.jsonl"].decode().splitlines()]
        rows[0]["payload"] = "not-a-dict"
        members["entities.jsonl"] = "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
            for row in rows
        ).encode()

    tampered = tmp_path / "bad-payload.lise-pack.tar.gz"
    _rewrite_pack(out, tampered, mutate)
    verification = verify_pack(tampered)
    assert verification.valid is False
    assert any("valid corpus record" in problem for problem in verification.problems)


def test_verify_cross_checks_the_manifest_counts(tmp_path: Path) -> None:
    source, artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()
    members = _members(out)
    manifest = json.loads(members["manifest.json"])
    manifest["counts"]["paper"] = 999
    manifest["licenses"]["cc-by-4.0"] = 50
    content = {name: data for name, data in members.items() if name != "manifest.json"}
    manifest["merkle_sha256"] = _merkle(content)
    members["manifest.json"] = json.dumps(manifest, sort_keys=True).encode()
    _write_archive(tmp_path / "lying.lise-pack.tar.gz", members)
    verification = verify_pack(tmp_path / "lying.lise-pack.tar.gz")
    assert verification.valid is False
    assert any("counts" in problem for problem in verification.problems)
    assert any("licenses" in problem for problem in verification.problems)


def test_import_stores_the_normalized_artifact(tmp_path: Path) -> None:
    artifacts = InMemoryArtifactStore()
    source = SqliteKernel(tmp_path / "source.db")
    paper_id = attach_paper(
        source,
        Paper(
            title="Open",
            authors=("A",),
            year=2020,
            doi="10.1000/open-1",
            license="cc-by-4.0",
            allowed_use="open",
        ),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=TEXT,
    )
    quote = "KD reduced tumour volume at day 20"
    attach_claim(
        source,
        Claim(
            text="KD reduced tumour volume at day 20.",
            paper_id=paper_id,
            locator="Results",
            quote=quote,
            quote_offsets=_offset(TEXT, quote),
        ),
        session_id="s1",
        artifact_store=artifacts,
    )
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()
    digest = sha256_of(TEXT)

    def crlf(members: dict[str, bytes]) -> None:
        members[f"artifacts/{digest}.txt"] = TEXT.replace("\n", "\r\n").encode()

    crlf_pack = tmp_path / "crlf.lise-pack.tar.gz"
    _rewrite_pack(out, crlf_pack, crlf)
    assert verify_pack(crlf_pack).valid is True
    target_artifacts = InMemoryArtifactStore()
    with SqliteKernel(tmp_path / "target.db") as target:
        report = import_pack(target, crlf_pack, artifact_store=target_artifacts)
        assert report.quotes_checked == 1
        assert target_artifacts.has(digest)
        assert target_artifacts.get(digest) == TEXT
    bad = tmp_path / "bad-artifact.lise-pack.tar.gz"
    _rewrite_pack(
        out, bad, lambda members: members.update({f"artifacts/{digest}.txt": b"tampered text"})
    )
    verification = verify_pack(bad)
    assert verification.valid is False
    assert any("artifact" in problem and "hash" in problem for problem in verification.problems)


def test_verify_refuses_too_many_members(tmp_path: Path) -> None:
    path = tmp_path / "many.lise-pack.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for index in range(10_001):
            data = b"x"
            info = tarfile.TarInfo(f"artifacts/{index}.txt")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    with pytest.raises(ValidationError, match="members"):
        verify_pack(path)


def test_import_without_quote_checks_transfers_tampered_quotes(tmp_path: Path) -> None:
    source, artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()

    def mutate(members: dict[str, bytes]) -> None:
        rows = [json.loads(line) for line in members["entities.jsonl"].decode().splitlines()]
        for row in rows:
            if row["kind"] == "claim":
                row["payload"]["quote"] = row["payload"]["quote"].replace("day 20", "day 21")
        members["entities.jsonl"] = "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
            for row in rows
        ).encode()

    tampered = tmp_path / "tampered.lise-pack.tar.gz"
    _rewrite_pack(out, tampered, mutate)
    assert verify_pack(tampered).valid is True
    with SqliteKernel(tmp_path / "target.db") as target:
        report = import_pack(target, tampered, artifact_store=artifacts, verify_quotes=False)
        assert report.quotes_checked == 0
        assert report.imported["claim"] == 2


def test_merkle_covers_links_topics_and_artifacts(tmp_path: Path) -> None:
    source, artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()
    for member_name in ("links.jsonl", "topics.jsonl"):
        members = _members(out)
        members[member_name] = members[member_name] + b"\n"
        tampered = tmp_path / f"tampered-{member_name}.tar.gz"
        _write_archive(tampered, members)
        verification = verify_pack(tampered)
        assert verification.valid is False, member_name
        assert any("merkle" in problem for problem in verification.problems), member_name


def test_duplicate_members_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "duplicate.lise-pack.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for _ in range(2):
            data = b"{}\\n"
            info = tarfile.TarInfo("entities.jsonl")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    with pytest.raises(ValidationError, match="twice"):
        verify_pack(path)


# -- session facts, topic divergence, archive hardening -------------------


def test_session_bound_topic_membership_round_trips(tmp_path: Path) -> None:
    artifacts = InMemoryArtifactStore()
    source = SqliteKernel(tmp_path / "source.db")
    source.corpus().add_topic("t1", title="Keto", question="q", created_at="2026-01-01T00:00:00Z")
    source.set_fact("sX", "topic_id", {"topic_id": "t1"})
    paper_id = attach_paper(
        source,
        Paper(
            title="Session bound",
            authors=("A",),
            year=2020,
            doi="10.1000/session-1",
            license="cc-by-4.0",
            allowed_use="open",
        ),
        session_id="sX",
        artifact_store=artifacts,
        artifact_text=TEXT,
    )
    quote = "KD reduced tumour volume at day 20"
    claim_id = attach_claim(
        source,
        Claim(
            text="KD reduced tumour volume at day 20.",
            paper_id=paper_id,
            locator="Results",
            quote=quote,
            quote_offsets=_offset(TEXT, quote),
        ),
        session_id="sX",
        artifact_store=artifacts,
    )
    out = tmp_path / "session.lise-pack.tar.gz"
    manifest = export_pack(source, out, topic_id="t1", artifact_store=artifacts)
    assert manifest.counts["session_facts"] == 1
    source.close()
    with SqliteKernel(tmp_path / "target.db") as target:
        report = import_pack(target, out, artifact_store=artifacts)
        assert report.facts == 1
        assert {entity.id for entity in target.corpus().page(topic_id="t1")} == {
            paper_id,
            claim_id,
        }
        assert set(target.corpus().claim_ids_for_cluster(topic_id="t1")) == {claim_id}


def test_refused_import_leaves_the_artifact_store_untouched(tmp_path: Path) -> None:
    source, artifacts, ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()

    def mutate(members: dict[str, bytes]) -> None:
        rows = [json.loads(line) for line in members["entities.jsonl"].decode().splitlines()]
        for row in rows:
            if row["id"] == ids["paper"]:
                row["payload"]["title"] = "A different title"
        members["entities.jsonl"] = "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
            for row in rows
        ).encode()

    tampered = tmp_path / "diverged.lise-pack.tar.gz"
    _rewrite_pack(out, tampered, mutate)
    with SqliteKernel(tmp_path / "target.db") as target:
        import_pack(target, out, artifact_store=artifacts)
        spare = InMemoryArtifactStore()
        spare.put(CLOSED_TEXT)
        with pytest.raises(ValidationError, match="differs"):
            import_pack(target, tampered, artifact_store=spare)
        assert not spare.has(sha256_of(TEXT))


def test_import_refuses_a_conflicting_topic(tmp_path: Path) -> None:
    source, artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()
    with SqliteKernel(tmp_path / "target.db") as target:
        target.corpus().add_topic(
            "t1",
            title="Another project",
            question="",
            created_at="2026-02-02T00:00:00Z",
            domain="materials",
        )
        with pytest.raises(ValidationError, match="topic"):
            import_pack(target, out, artifact_store=artifacts)
        assert target.corpus().count() == 0
        topic = target.corpus().get_topic("t1")
        assert topic is not None and topic["domain"] == "materials"


def test_archive_members_must_be_regular_relative_files(tmp_path: Path) -> None:
    traversal = tmp_path / "traversal.lise-pack.tar.gz"
    with tarfile.open(traversal, "w:gz") as archive:
        data = b"x"
        info = tarfile.TarInfo("../escape.txt")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    with pytest.raises(ValidationError, match="regular relative file"):
        verify_pack(traversal)
    symlink = tmp_path / "symlink.lise-pack.tar.gz"
    with tarfile.open(symlink, "w:gz") as archive:
        info = tarfile.TarInfo("artifacts/link.txt")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        archive.addfile(info)
    with pytest.raises(ValidationError, match="regular relative file"):
        verify_pack(symlink)


def test_verify_cross_checks_the_manifest_domain(tmp_path: Path) -> None:
    source, artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()

    def mutate(members: dict[str, bytes]) -> None:
        rows = [json.loads(line) for line in members["topics.jsonl"].decode().splitlines()]
        for row in rows:
            row["domain"] = "materials"
        members["topics.jsonl"] = "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
            for row in rows
        ).encode()

    tampered = tmp_path / "domain.lise-pack.tar.gz"
    _rewrite_pack(out, tampered, mutate)
    verification = verify_pack(tampered)
    assert verification.valid is False
    assert any("domain" in problem for problem in verification.problems)


# -- second review pass: scope closure, link divergence, bindings -------


def test_topic_scoped_export_carries_referenced_topics(tmp_path: Path) -> None:
    artifacts = InMemoryArtifactStore()
    source = SqliteKernel(tmp_path / "source.db")
    source.corpus().add_topic(
        "t1", title="Keto", question="q", created_at="2026-01-01T00:00:00Z", domain="biomed"
    )
    source.corpus().add_topic(
        "t2", title="Physics", question="q", created_at="2026-01-01T00:00:00Z", domain="physics"
    )
    source.set_fact("sX", "topic_id", {"topic_id": "t1"})
    paper_id = attach_paper(
        source,
        Paper(
            title="Cross tagged",
            authors=("A",),
            year=2020,
            doi="10.1000/cross-1",
            published_at="2020-05-01",
            license="cc-by-4.0",
            allowed_use="open",
        ),
        session_id="sX",
        topic_id="t2",
        artifact_store=artifacts,
        artifact_text=TEXT,
    )
    quote = "KD reduced tumour volume at day 20"
    claim_id = attach_claim(
        source,
        Claim(
            text="KD reduced tumour volume at day 20.",
            paper_id=paper_id,
            locator="Results",
            quote=quote,
            quote_offsets=_offset(TEXT, quote),
        ),
        session_id="sX",
        topic_id="t2",
        artifact_store=artifacts,
    )
    out = tmp_path / "scope.lise-pack.tar.gz"
    export_pack(source, out, topic_id="t1", artifact_store=artifacts)
    assert source.corpus().claim_ids_for_cluster(domain="physics") == [claim_id]
    source.close()
    with SqliteKernel(tmp_path / "target.db") as target:
        import_pack(target, out, artifact_store=artifacts)
        assert target.corpus().get_topic("t2") is not None
        assert target.corpus().claim_ids_for_cluster(domain="physics") == [claim_id]


def test_import_refuses_a_same_version_link_divergence(tmp_path: Path) -> None:
    source, artifacts, ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()

    def mutate(members: dict[str, bytes]) -> None:
        rows = [json.loads(line) for line in members["links.jsonl"].decode().splitlines()]
        for row in rows:
            if row["src_id"] == ids["claim"] and row["rel"] == "claim_of":
                row["justification"] = "a different reason for the same edge"
        members["links.jsonl"] = "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
            for row in rows
        ).encode()

    tampered = tmp_path / "diverged-links.lise-pack.tar.gz"
    _rewrite_pack(out, tampered, mutate)
    with SqliteKernel(tmp_path / "target.db") as target:
        import_pack(target, out, artifact_store=artifacts)
        with pytest.raises(ValidationError, match="link"):
            import_pack(target, tampered, artifact_store=artifacts)


def test_import_refuses_a_changed_entity_binding(tmp_path: Path) -> None:
    source, artifacts, ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()

    def mutate(members: dict[str, bytes]) -> None:
        rows = [json.loads(line) for line in members["entities.jsonl"].decode().splitlines()]
        for row in rows:
            if row["id"] == ids["claim"]:
                row["topic_id"] = "some-other-topic"
        members["entities.jsonl"] = "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
            for row in rows
        ).encode()

    tampered = tmp_path / "rebound.lise-pack.tar.gz"
    _rewrite_pack(out, tampered, mutate)
    with SqliteKernel(tmp_path / "target.db") as target:
        import_pack(target, out, artifact_store=artifacts)
        with pytest.raises(ValidationError, match="differs"):
            import_pack(target, tampered, artifact_store=artifacts)


def test_session_scoped_export_carries_the_referenced_paper(tmp_path: Path) -> None:
    artifacts = InMemoryArtifactStore()
    source = SqliteKernel(tmp_path / "source.db")
    paper_id = attach_paper(
        source,
        Paper(
            title="Paper elsewhere",
            authors=("A",),
            year=2020,
            doi="10.1000/orphan-1",
            published_at="2020-05-01",
            license="cc-by-4.0",
            allowed_use="open",
        ),
        session_id="sA",
        artifact_store=artifacts,
        artifact_text=TEXT,
    )
    quote = "KD reduced tumour volume at day 20"
    claim_id = attach_claim(
        source,
        Claim(
            text="KD reduced tumour volume at day 20.",
            paper_id=paper_id,
            locator="Results",
            quote=quote,
            quote_offsets=_offset(TEXT, quote),
        ),
        session_id="sB",
        artifact_store=artifacts,
    )
    out = tmp_path / "session-only.lise-pack.tar.gz"
    manifest = export_pack(source, out, session_id="sB", artifact_store=artifacts)
    assert manifest.counts["paper"] == 1
    source.close()
    with SqliteKernel(tmp_path / "target.db") as target:
        import_pack(target, out, verify_quotes=False)
        assert target.corpus().get(paper_id) is not None
        assert target.corpus().claim_ids_for_cluster(published_before="2021-01-01") == [claim_id]


def test_pack_format_version_is_two_and_old_packs_are_refused(tmp_path: Path) -> None:
    source, artifacts, _ids = _corpus(tmp_path)
    out = tmp_path / "corpus.lise-pack.tar.gz"
    export_pack(source, out, artifact_store=artifacts)
    source.close()
    members = _members(out)
    manifest = json.loads(members["manifest.json"])
    manifest["format_version"] = "lise.pack/1"
    content = {name: data for name, data in members.items() if name != "manifest.json"}
    manifest["merkle_sha256"] = _merkle(content)
    members["manifest.json"] = json.dumps(manifest, sort_keys=True).encode()
    _write_archive(tmp_path / "old.lise-pack.tar.gz", members)
    with pytest.raises(ValidationError, match="format"):
        verify_pack(tmp_path / "old.lise-pack.tar.gz")

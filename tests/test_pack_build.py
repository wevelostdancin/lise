"""pack build: a deterministic corpus pack from a local literature lake."""

from __future__ import annotations

import json
import sqlite3
import tarfile
from pathlib import Path

import pytest

from lise.artifacts import InMemoryArtifactStore, normalize_text, sha256_of
from lise.cli import main
from lise.kernel import SqliteKernel
from lise.models import ValidationError
from lise.packbuild import build_pack, license_family
from lise.packs import FORMAT_VERSION, import_pack, verify_pack
from lise_lake.store import LakeStore

QUERY = "CRISPR resistance"


def _work(work_id: str, **fields: object) -> dict[str, object]:
    row: dict[str, object] = {
        "work_id": work_id,
        "title": f"CRISPR resistance study {work_id}",
        "abstract": "CRISPR resistance was measured in a real experiment.",
        "year": 2021,
    }
    row.update(fields)
    return row


def _oa(work_id: str, **fields: object) -> dict[str, object]:
    return _work(work_id, **{"is_oa": 1, "license": "cc-by-4.0", "doi": "10.1000/x", **fields})


def _lake(tmp_path: Path, rows: list[dict[str, object]]) -> Path:
    path = tmp_path / "lake.db"
    lake = LakeStore(path)
    lake.upsert_works(rows)
    lake.close()
    return path


def _rows() -> list[dict[str, object]]:
    return [
        _oa("W1", doi="10.1000/w1", title="CRISPR resistance W1"),
        _oa("W2", doi="10.1000/w2", license="CC0-1.0", title="CRISPR resistance W2"),
        _oa("W3", doi="10.1000/w3", license="cc-by-nc-4.0", title="CRISPR resistance W3"),
        _oa("W4", doi="10.1000/w4", is_oa=0, title="CRISPR resistance W4"),
        _oa(
            "W5",
            doi="10.1000/w5",
            title="Unrelated physiology paper",
            abstract="Sleep and circadian rhythm were recorded.",
        ),
    ]


def test_build_admits_only_oa_allowed_works_and_reports_the_rest(tmp_path: Path) -> None:
    lake = _lake(tmp_path, _rows())
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    text = "A real open-access abstract.\nWith a second line.\n"
    (artifacts / "W1.txt").write_text(text, encoding="utf-8")
    out = tmp_path / "packs" / "crispr.lise-pack.tar.gz"

    report = build_pack(
        domain="crispr",
        lake=lake,
        query=QUERY,
        limit=10,
        out=out,
        artifacts_dir=artifacts,
    )

    assert report.selected == 4
    assert report.written_papers == 2
    assert report.written_artifacts == 1
    assert report.skipped == {"license_not_allowed": 1, "not_open_access": 1}
    assert len(report.sha256) == 64
    assert report.out == str(out)

    verification = verify_pack(out)
    assert verification.valid is True, verification.problems
    assert verification.manifest.domain == "crispr"
    assert verification.manifest.format_version == FORMAT_VERSION
    assert verification.manifest.counts["paper"] == 2
    assert verification.manifest.counts["artifacts"] == 1
    assert verification.manifest.counts["feedback"] == 0

    with SqliteKernel(tmp_path / "target.db") as target:
        store = InMemoryArtifactStore()
        imported = import_pack(target, out, artifact_store=store)
        assert imported.imported["paper"] == 2
        assert imported.quotes_checked == 0
        assert store.has(sha256_of(normalize_text(text)))


def test_build_is_byte_identical_across_runs(tmp_path: Path) -> None:
    lake = _lake(tmp_path, _rows())
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "W2.txt").write_text("A stable open text.\n", encoding="utf-8")
    first = tmp_path / "a.lise-pack.tar.gz"
    second = tmp_path / "b.lise-pack.tar.gz"

    a = build_pack(
        domain="crispr", lake=lake, query=QUERY, limit=10, out=first, artifacts_dir=artifacts
    )
    b = build_pack(
        domain="crispr", lake=lake, query=QUERY, limit=10, out=second, artifacts_dir=artifacts
    )

    assert a.sha256 == b.sha256
    assert first.read_bytes() == second.read_bytes()


def test_build_respects_the_limit_in_a_stable_order(tmp_path: Path) -> None:
    rows = [_oa(f"W{index:02d}", doi=f"10.1000/w{index}") for index in range(6)]
    lake = _lake(tmp_path, rows)

    build_pack(domain="crispr", lake=lake, query=QUERY, limit=2, out=tmp_path / "x.pack")

    with tarfile.open(tmp_path / "x.pack") as archive:
        entities = [
            json.loads(line) for line in archive.extractfile("entities.jsonl").read().splitlines()
        ]
    assert [str(row["payload"]["title"]) for row in entities] == [
        "CRISPR resistance study W00",
        "CRISPR resistance study W01",
    ]


def test_build_invents_no_claims(tmp_path: Path) -> None:
    lake = _lake(tmp_path, _rows()[:2])

    out = tmp_path / "papers-only.pack"
    build_pack(domain="crispr", lake=lake, query=QUERY, limit=10, out=out)

    with tarfile.open(out) as archive:
        entities = [
            json.loads(line) for line in archive.extractfile("entities.jsonl").read().splitlines()
        ]
    assert entities
    assert {row["kind"] for row in entities} == {"paper"}
    with SqliteKernel(tmp_path / "target.db") as target:
        import_pack(target, out)
        assert target.corpus().count() == 2


def test_build_expands_query_terms_with_ontology_synonyms(tmp_path: Path) -> None:
    lake = _lake(
        tmp_path,
        [
            _oa("W1", doi="10.1000/w1", title="Cas9 editing", abstract="Cas9 was used."),
            _oa("W2", doi="10.1000/w2", title="Cpf1 nuclease", abstract="Cpf1 was used."),
            _oa("W3", doi="10.1000/w3", title="Unrelated", abstract="No nuclease here."),
        ],
    )
    ontology = tmp_path / "ontology.db"
    with sqlite3.connect(ontology) as conn:
        conn.execute(
            "CREATE TABLE ontology_terms (form TEXT NOT NULL, label TEXT NOT NULL,"
            " curie TEXT NOT NULL, ontology TEXT NOT NULL DEFAULT '',"
            " entity_type TEXT NOT NULL DEFAULT '', organism TEXT NOT NULL DEFAULT '',"
            " synonym INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (form, curie))"
        )
        conn.executemany(
            "INSERT INTO ontology_terms (form, label, curie) VALUES (?, ?, ?)",
            [("cas9", "Cas9", "GO:0001"), ("cpf1", "Cpf1", "GO:0001")],
        )

    plain = build_pack(
        domain="crispr", lake=lake, query="cas9", limit=10, out=tmp_path / "plain.pack"
    )
    expanded = build_pack(
        domain="crispr",
        lake=lake,
        query="cas9",
        limit=10,
        out=tmp_path / "expanded.pack",
        ontology=ontology,
    )

    assert plain.selected == 1
    assert expanded.selected == 2


def test_build_rejects_an_empty_query(tmp_path: Path) -> None:
    lake = _lake(tmp_path, _rows()[:1])
    with pytest.raises(ValidationError, match="term"):
        build_pack(domain="crispr", lake=lake, query="   ", limit=1, out=tmp_path / "x.pack")


def test_build_cli_prints_the_report_as_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lake = _lake(tmp_path, _rows()[:2])
    out = tmp_path / "cli.pack"

    code = main(
        [
            "pack",
            "build",
            "--domain",
            "crispr",
            "--lake",
            str(lake),
            "--query",
            QUERY,
            "--limit",
            "5",
            "--out",
            str(out),
            "--json",
        ]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["selected"] == 2
    assert report["written_papers"] == 2
    assert report["written_artifacts"] == 0
    assert out.exists()


@pytest.mark.parametrize(
    ("text", "family"),
    [
        ("", "unknown"),
        ("All rights reserved by the authors", "unknown"),
        ("proprietary; rights retained by the publisher", "unknown"),
        ("no license by request", "unknown"),
        ("nonpublic domain stuff", "unknown"),
        ("CC BY-NC 4.0", "cc-by-nc"),
        ("cc-by-nc-4.0", "cc-by-nc"),
        ("CC BY-ND 4.0", "cc-by-nd"),
        ("CC0 1.0", "cc0"),
        ("CC BY 4.0", "cc-by"),
        ("https://creativecommons.org/licenses/by/4.0/", "cc-by"),
        ("https://creativecommons.org/licenses/by-sa/4.0/", "cc-by-sa"),
        ("public domain", "cc0"),
        ("NOT licensed under CC BY 4.0; all rights reserved", "unknown"),
        ("no license under cc by, all rights reserved", "unknown"),
        ("All rights reserved. CC BY does not apply.", "unknown"),
        ("This work is not cc0; proprietary", "unknown"),
        ("Unlicensed material that mentions CC BY", "unknown"),
        ("CC BY-SA license does not apply to this work", "unknown"),
        ("not licensed under CC BY-SA 4.0", "unknown"),
        ("proprietary; CC BY 4.0", "unknown"),
    ],
)
def test_license_family_names_real_statements(text: str, family: str) -> None:
    assert license_family(text) == family


def test_build_rejects_an_unknown_license_in_the_allowlist(tmp_path: Path) -> None:
    lake = _lake(tmp_path, _rows()[:1])
    with pytest.raises(ValidationError, match="not one of"):
        build_pack(
            domain="crispr",
            lake=lake,
            query=QUERY,
            limit=1,
            out=tmp_path / "x.pack",
            license_allow="cc-by-nc",
        )


def test_build_rejects_a_missing_lake(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="lake not found"):
        build_pack(
            domain="crispr",
            lake=tmp_path / "no.db",
            query=QUERY,
            limit=1,
            out=tmp_path / "x.pack",
        )


def test_build_rejects_a_file_that_is_not_a_lake(tmp_path: Path) -> None:
    fake = tmp_path / "fake.db"
    fake.write_text("not a lake", encoding="utf-8")
    with pytest.raises(ValidationError, match="not a readable lake"):
        build_pack(domain="crispr", lake=fake, query=QUERY, limit=1, out=tmp_path / "x.pack")


def test_build_rejects_a_missing_or_unreadable_ontology(tmp_path: Path) -> None:
    lake = _lake(tmp_path, _rows()[:1])
    with pytest.raises(ValidationError, match="ontology not found"):
        build_pack(
            domain="crispr",
            lake=lake,
            query=QUERY,
            limit=1,
            out=tmp_path / "x.pack",
            ontology=tmp_path / "no.db",
        )
    fake = tmp_path / "fake.db"
    fake.write_text("not an ontology", encoding="utf-8")
    with pytest.raises(ValidationError, match="not a readable ontology"):
        build_pack(
            domain="crispr",
            lake=lake,
            query=QUERY,
            limit=1,
            out=tmp_path / "x.pack",
            ontology=fake,
        )


def test_build_rejects_a_zero_limit(tmp_path: Path) -> None:
    lake = _lake(tmp_path, _rows()[:1])
    with pytest.raises(ValidationError, match="limit"):
        build_pack(domain="crispr", lake=lake, query=QUERY, limit=0, out=tmp_path / "x.pack")


def test_build_separates_no_identifier_from_bad_year(tmp_path: Path) -> None:
    lake = _lake(
        tmp_path,
        [
            _oa("unidentified", doi="", title="CRISPR resistance anonymous"),
            _oa("W2", doi="10.1000/w2", year=None),
        ],
    )
    report = build_pack(domain="crispr", lake=lake, query=QUERY, limit=10, out=tmp_path / "x.pack")
    assert report.written_papers == 0
    assert report.skipped == {"bad_year": 1, "no_identifier": 1}


def test_build_uses_the_work_id_scheme_when_identifier_columns_are_empty(tmp_path: Path) -> None:
    lake = _lake(tmp_path, [_oa("pmid:4242", doi="", title="CRISPR resistance from PMID")])
    out = tmp_path / "x.pack"
    build_pack(domain="crispr", lake=lake, query=QUERY, limit=1, out=out)
    with tarfile.open(out) as archive:
        rows = [
            json.loads(line) for line in archive.extractfile("entities.jsonl").read().splitlines()
        ]
    assert rows[0]["payload"]["pmid"] == "4242"


def test_build_uses_a_local_identity_when_only_an_artifact_exists(tmp_path: Path) -> None:
    lake = _lake(tmp_path, [_oa("unidentified", doi="", title="CRISPR resistance local")])
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "unidentified.txt").write_text("A real text.\n", encoding="utf-8")
    out = tmp_path / "x.pack"
    report = build_pack(
        domain="crispr", lake=lake, query=QUERY, limit=1, out=out, artifacts_dir=artifacts
    )
    assert report.written_papers == 1
    assert report.written_artifacts == 1
    with tarfile.open(out) as archive:
        rows = [
            json.loads(line) for line in archive.extractfile("entities.jsonl").read().splitlines()
        ]
    assert rows[0]["id"].startswith("paper:local:")


def test_closed_prose_license_never_ships_its_text(tmp_path: Path) -> None:
    lake = _lake(
        tmp_path,
        [_oa("W1", doi="10.1000/w1", license="All rights reserved by the authors")],
    )
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    text = "This text must not travel.\n"
    (artifacts / "W1.txt").write_text(text, encoding="utf-8")
    out = tmp_path / "x.pack"

    report = build_pack(
        domain="crispr", lake=lake, query=QUERY, limit=10, out=out, artifacts_dir=artifacts
    )

    assert report.skipped == {"license_not_allowed": 1}
    assert report.written_papers == 0
    with tarfile.open(out) as archive:
        assert not [name for name in archive.getnames() if name.startswith("artifacts/")]


@pytest.mark.parametrize("license_text", ["public domain", "CC0 1.0"])
def test_explicit_open_phrases_are_admitted(tmp_path: Path, license_text: str) -> None:
    lake = _lake(tmp_path, [_oa("W1", doi="10.1000/w1", license=license_text)])
    report = build_pack(domain="crispr", lake=lake, query=QUERY, limit=10, out=tmp_path / "x.pack")
    assert report.written_papers == 1
    assert report.skipped == {}


def test_dirty_lake_row_is_skipped_without_aborting_the_build(tmp_path: Path) -> None:
    lake = _lake(
        tmp_path,
        [
            _oa("W1", doi="10.1000/w1", title="CRISPR resistance good"),
            _oa("W2", doi="10.1000/w2", title="CRISPR resistance " + "x" * 9000),
        ],
    )
    out = tmp_path / "x.pack"

    report = build_pack(domain="crispr", lake=lake, query=QUERY, limit=10, out=out)

    assert report.written_papers == 1
    assert report.skipped == {"invalid_payload": 1}
    assert report.selected == report.written_papers + sum(report.skipped.values())
    with SqliteKernel(tmp_path / "target.db") as target:
        import_pack(target, out)
        assert target.corpus().count() == 1


def test_entities_are_sorted_by_row_id_not_work_id(tmp_path: Path) -> None:
    lake = _lake(
        tmp_path,
        [
            _oa("A-work", doi="10.1000/z", title="CRISPR resistance z"),
            _oa("Z-work", doi="10.1000/a", title="CRISPR resistance a"),
        ],
    )
    out = tmp_path / "x.pack"
    build_pack(domain="crispr", lake=lake, query=QUERY, limit=10, out=out)
    with tarfile.open(out) as archive:
        rows = [
            json.loads(line) for line in archive.extractfile("entities.jsonl").read().splitlines()
        ]
    ids = [str(row["id"]) for row in rows]
    assert ids == ["paper:doi:10.1000/a", "paper:doi:10.1000/z"]


def test_symlinked_artifact_is_not_shipped(tmp_path: Path) -> None:
    lake = _lake(tmp_path, [_oa("W1", doi="10.1000/w1")])
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("A text that must not travel.\n", encoding="utf-8")
    (artifacts / "W1.txt").symlink_to(victim)
    out = tmp_path / "x.pack"

    report = build_pack(
        domain="crispr", lake=lake, query=QUERY, limit=10, out=out, artifacts_dir=artifacts
    )

    assert report.written_artifacts == 0
    with tarfile.open(out) as archive:
        assert not [name for name in archive.getnames() if name.startswith("artifacts/")]


def test_artifact_slug_collision_is_refused(tmp_path: Path) -> None:
    lake = _lake(
        tmp_path,
        [
            _oa("a:b", doi="10.1000/w1"),
            _oa("a_b", doi="10.1000/w2"),
        ],
    )
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "a_b.txt").write_text("One text.\n", encoding="utf-8")

    with pytest.raises(ValidationError, match="slug collision"):
        build_pack(
            domain="crispr",
            lake=lake,
            query=QUERY,
            limit=10,
            out=tmp_path / "x.pack",
            artifacts_dir=artifacts,
        )


def test_artifact_byte_budgets_are_enforced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import lise.packbuild as module

    lake = _lake(tmp_path, [_oa("W1", doi="10.1000/w1")])
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "W1.txt").write_text("0123456789abcdefghij", encoding="utf-8")
    monkeypatch.setattr(module, "_MAX_MEMBER_BYTES", 8)
    oversized = build_pack(
        domain="crispr",
        lake=lake,
        query=QUERY,
        limit=10,
        out=tmp_path / "x.pack",
        artifacts_dir=artifacts,
    )
    assert oversized.skipped == {"invalid_artifact": 1}
    assert oversized.written_papers == 0
    monkeypatch.setattr(module, "_MAX_MEMBER_BYTES", 64)
    monkeypatch.setattr(module, "_MAX_TOTAL_BYTES", 8)
    with pytest.raises(ValidationError, match="artifacts exceed"):
        build_pack(
            domain="crispr",
            lake=lake,
            query=QUERY,
            limit=10,
            out=tmp_path / "y.pack",
            artifacts_dir=artifacts,
        )


def test_old_lake_schema_is_refused_with_a_reason(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE works (work_id TEXT, title TEXT, abstract TEXT, year INTEGER,"
            " published_day TEXT, doi TEXT, pmid TEXT, pmcid TEXT, arxiv_id TEXT, is_oa INTEGER)"
        )
    with pytest.raises(ValidationError, match="missing column"):
        build_pack(domain="crispr", lake=path, query=QUERY, limit=1, out=tmp_path / "x.pack")


@pytest.mark.parametrize(
    "license_text",
    [
        "NOT licensed under CC BY 4.0; all rights reserved",
        "no license under cc by, all rights reserved",
        "All rights reserved. CC BY does not apply.",
        "This work is not cc0; proprietary",
    ],
)
def test_negated_license_never_ships_the_text(tmp_path: Path, license_text: str) -> None:
    lake = _lake(tmp_path, [_oa("W1", doi="10.1000/w1", license=license_text)])
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "W1.txt").write_text("Closed text.\n", encoding="utf-8")
    out = tmp_path / "x.pack"

    report = build_pack(
        domain="crispr", lake=lake, query=QUERY, limit=10, out=out, artifacts_dir=artifacts
    )

    assert report.skipped == {"license_not_allowed": 1}
    with tarfile.open(out) as archive:
        assert not [name for name in archive.getnames() if name.startswith("artifacts/")]


def test_duplicate_identity_is_skipped_and_the_pack_stays_valid(tmp_path: Path) -> None:
    lake = _lake(
        tmp_path,
        [
            _oa("W1", doi="10.1000/same"),
            _oa("W2", doi="10.1000/same", title="CRISPR resistance duplicate"),
        ],
    )
    out = tmp_path / "x.pack"

    report = build_pack(domain="crispr", lake=lake, query=QUERY, limit=10, out=out)

    assert report.selected == 2
    assert report.written_papers == 1
    assert report.skipped == {"duplicate_identity": 1}
    assert report.selected == report.written_papers + sum(report.skipped.values())
    assert verify_pack(out).valid is True


def test_a_broken_artifact_is_skipped_without_aborting_the_build(tmp_path: Path) -> None:
    lake = _lake(
        tmp_path,
        [
            _oa("W1", doi="10.1000/w1"),
            _oa("W2", doi="10.1000/w2"),
        ],
    )
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "W1.txt").write_bytes(b"\xff\xfe\x00not utf-8")
    (artifacts / "W2.txt").write_text("A valid open text.\n", encoding="utf-8")
    out = tmp_path / "x.pack"

    report = build_pack(
        domain="crispr", lake=lake, query=QUERY, limit=10, out=out, artifacts_dir=artifacts
    )

    assert report.written_papers == 1
    assert report.written_artifacts == 1
    assert report.skipped == {"invalid_artifact": 1}
    assert report.selected == report.written_papers + sum(report.skipped.values())
    assert verify_pack(out).valid is True

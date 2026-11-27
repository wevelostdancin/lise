"""The command line over a real database: init, list, export, audit."""

from __future__ import annotations

from pathlib import Path

from atlas.cli import main
from atlas.kernel import SqliteKernel
from atlas.models import Claim
from atlas.service import attach_claim, attach_entity


def _seeded(db: Path) -> None:
    """A database with one paper, one claim and one topic."""
    with SqliteKernel(db) as kernel:
        paper = attach_entity(
            kernel,
            "paper",
            {
                "title": "Suberin and drought",
                "authors": ["A. Author"],
                "year": 2026,
                "abstract": "",
                "pmid": "12345678",
            },
            session_id="s1",
        )
        attach_claim(
            kernel,
            Claim(
                text="Suberin rises under drought",
                paper_id=paper,
                locator="section:Results#p1",
                quote="suberin rose",
            ),
            session_id="s1",
        )


def test_init_reports_the_schema_version(tmp_path: Path, capsys) -> None:
    db = tmp_path / "atlas.db"
    assert main(["init", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "schema v" in out
    assert db.exists()


def test_list_shows_the_attached_entities(tmp_path: Path, capsys) -> None:
    db = tmp_path / "atlas.db"
    _seeded(db)
    assert main(["list", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "paper" in out
    assert "claim" in out
    assert "Suberin and drought" in out


def test_show_prints_one_entity_as_json(tmp_path: Path, capsys) -> None:
    db = tmp_path / "atlas.db"
    _seeded(db)
    with SqliteKernel(db) as kernel, kernel.locked() as conn:
        entity_id = conn.execute(
            "SELECT id FROM corpus_entities WHERE kind = ?", ("paper",)
        ).fetchone()["id"]
    assert main(["show", "--db", str(db), entity_id]) == 0
    out = capsys.readouterr().out
    assert '"kind": "paper"' in out


def test_bibtex_exports_the_papers(tmp_path: Path, capsys) -> None:
    db = tmp_path / "atlas.db"
    _seeded(db)
    assert main(["bibtex", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "@article{pmid12345678" in out
    assert "Suberin and drought" in out


def test_audit_shows_the_attachments(tmp_path: Path, capsys) -> None:
    db = tmp_path / "atlas.db"
    _seeded(db)
    assert main(["audit", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "corpus.attach" in out


def test_unknown_entity_is_a_nonzero_exit(tmp_path: Path, capsys) -> None:
    db = tmp_path / "atlas.db"
    _seeded(db)
    assert main(["show", "--db", str(db), "nope"]) == 1
    assert "unknown entity" in capsys.readouterr().err

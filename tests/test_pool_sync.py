"""Tests for incremental catalogue sync: diff by version and by timestamp."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import pytest

from lise.cli import main
from lise.pool import Pool, init_pool
from lise.pool_build import (
    import_fulltext,
    import_scimago,
    import_works,
    sync_pmc_inventory,
    sync_works,
)

SCIMAGO = "Title,field,year,SJR,h-index,avg_citations,Issn,Sourceid\nA,Genetics,2024,10.0,5,1.0,1111-2222,1\n"


def _work(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "openalex_id": "W1",
        "doi": "10.1000/x",
        "pmcid": "PMC1",
        "title": "A work",
        "year": 2024,
        "issn_l": "1111-2222",
        "journal": "Journal A",
        "domain": "Life Sciences",
        "field": "Genetics",
        "subfield": "Molecular Biology",
        "topic": "Gene regulation",
        "topic_id": "T1",
        "is_oa": True,
        "license": "cc-by",
        "cited_by_count": 10,
        "updated_at": "2024-01-01T00:00:00",
    }
    base.update(changes)
    return base


def _inventory(path: Path, versions: list[str]) -> Path:
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        for version in versions:
            handle.write(
                f'"pmc-oa-opendata","metadata/{version}.json","2026-01-08T00:00:00Z","f25d"\n'
            )
    return path


def _fulltext(pool_path: Path) -> dict[str, dict[str, Any]]:
    with Pool(pool_path).connect() as connection:
        rows = connection.execute(
            "SELECT pmcid, pmc_version, source, sha256, chars, has_supplement FROM fulltext"
        ).fetchall()
    return {str(row["pmcid"]): dict(row) for row in rows}


def test_sync_adds_updates_and_leaves_same_versions_alone(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    old = _inventory(tmp_path / "old.csv.gz", ["PMC1.1", "PMC2.1"])
    from lise.pool_build import import_pmc_inventory

    assert import_pmc_inventory(old, pool_path) == 2
    fresh = _inventory(tmp_path / "new.csv.gz", ["PMC1.1", "PMC2.2", "PMC3.1"])

    report = sync_pmc_inventory(fresh, pool_path)

    assert report.source == "pmc-inventory"
    assert (report.seen, report.added, report.updated, report.unchanged) == (3, 1, 1, 1)
    assert report.stale == 0
    assert report.absent == 0
    rows = _fulltext(pool_path)
    assert rows["PMC1"]["pmc_version"] == "PMC1.1"
    assert rows["PMC2"]["pmc_version"] == "PMC2.2"
    assert rows["PMC3"]["pmc_version"] == "PMC3.1"

    again = sync_pmc_inventory(fresh, pool_path)

    assert (again.added, again.updated, again.unchanged) == (0, 0, 3)


def test_versions_are_compared_numerically_not_lexically(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)

    sync_pmc_inventory(_inventory(tmp_path / "a.csv.gz", ["PMC9.1"]), pool_path)
    newer = sync_pmc_inventory(_inventory(tmp_path / "b.csv.gz", ["PMC9.10"]), pool_path)
    older = sync_pmc_inventory(_inventory(tmp_path / "c.csv.gz", ["PMC9.2"]), pool_path)

    assert newer.updated == 1
    assert older.stale == 1
    assert older.updated == 0
    assert _fulltext(pool_path)["PMC9"]["pmc_version"] == "PMC9.10"


def test_absent_rows_are_reported_and_only_pruned_on_request(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_works(pool_path, [_work(pmcid="PMC1"), _work(openalex_id="W2", pmcid="PMC2")])
    from lise.pool_build import import_pmc_inventory

    import_pmc_inventory(_inventory(tmp_path / "old.csv.gz", ["PMC1.1", "PMC2.1"]), pool_path)
    shrunk = _inventory(tmp_path / "new.csv.gz", ["PMC1.1"])

    reported = sync_pmc_inventory(shrunk, pool_path)

    assert (reported.absent, reported.pruned) == (1, 0)
    assert "PMC2" in _fulltext(pool_path)
    with Pool(pool_path).connect() as connection:
        assert (
            connection.execute("SELECT has_full_text FROM works WHERE pmcid = 'PMC2'").fetchone()[0]
            == 1
        )

    pruned = sync_pmc_inventory(shrunk, pool_path, prune=True)

    assert (pruned.absent, pruned.pruned) == (1, 1)
    assert "PMC2" not in _fulltext(pool_path)
    with Pool(pool_path).connect() as connection:
        assert (
            connection.execute("SELECT has_full_text FROM works WHERE pmcid = 'PMC2'").fetchone()[0]
            == 0
        )


def test_a_truncated_scan_does_not_report_absence(tmp_path: Path) -> None:
    """Only a full inventory can say a PMCID is gone."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    from lise.pool_build import import_pmc_inventory

    import_pmc_inventory(
        _inventory(tmp_path / "old.csv.gz", ["PMC1.1", "PMC2.1", "PMC3.1"]), pool_path
    )
    head = _inventory(tmp_path / "head.csv.gz", ["PMC1.1", "PMC2.1", "PMC4.1"])

    report = sync_pmc_inventory(head, pool_path, limit=2)

    assert (report.seen, report.truncated, report.absent) == (2, True, 0)
    with pytest.raises(ValueError, match="truncated scan"):
        sync_pmc_inventory(head, pool_path, limit=2, prune=True)


def test_a_limit_that_ends_at_eof_still_establishes_absence(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    from lise.pool_build import import_pmc_inventory

    import_pmc_inventory(
        _inventory(tmp_path / "old.csv.gz", ["PMC1.1", "PMC2.1", "PMC3.1"]), pool_path
    )
    head = _inventory(tmp_path / "head.csv.gz", ["PMC1.1", "PMC2.1"])

    report = sync_pmc_inventory(head, pool_path, limit=2)

    assert (report.truncated, report.absent) == (False, 1)


def test_pruning_against_an_empty_inventory_is_refused(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    from lise.pool_build import import_pmc_inventory

    import_pmc_inventory(_inventory(tmp_path / "old.csv.gz", ["PMC1.1"]), pool_path)

    with pytest.raises(ValueError, match="lists no versions"):
        sync_pmc_inventory(_inventory(tmp_path / "empty.csv.gz", []), pool_path, prune=True)
    assert "PMC1" in _fulltext(pool_path)


def test_rows_of_another_source_are_not_absent(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_fulltext(
        pool_path,
        [{"pmcid": "PMC7", "source": "host", "pmc_version": "PMC7.1"}],
    )

    report = sync_pmc_inventory(_inventory(tmp_path / "empty.csv.gz", []), pool_path)

    assert report.absent == 0
    assert _fulltext(pool_path)["PMC7"]["source"] == "host"


def test_sync_keeps_columns_it_cannot_describe(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_fulltext(
        pool_path,
        [
            {
                "pmcid": "PMC1",
                "sha256": "abc",
                "chars": 42,
                "has_supplement": True,
                "source": "host",
                "pmc_version": None,
            }
        ],
    )

    report = sync_pmc_inventory(_inventory(tmp_path / "new.csv.gz", ["PMC1.1"]), pool_path)

    assert report.updated == 1
    row = _fulltext(pool_path)["PMC1"]
    assert (row["sha256"], row["chars"], row["has_supplement"]) == ("abc", 42, 1)
    assert row["pmc_version"] == "PMC1.1"


def test_sync_works_writes_only_rows_that_are_new_or_newer(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_works(pool_path, [_work(title="Stored")])

    report = sync_works(
        pool_path,
        [
            _work(title="Older", updated_at="2023-12-01T00:00:00"),
            _work(title="Same", updated_at="2024-01-01T00:00:00"),
            _work(title="Newer", updated_at="2025-01-01T00:00:00"),
            _work(openalex_id="W2", title="New work", updated_at="2024-06-01T00:00:00"),
        ],
        batch=1,
    )

    assert (report.seen, report.added, report.updated, report.unchanged, report.stale) == (
        4,
        1,
        1,
        1,
        1,
    )
    with Pool(pool_path).connect() as connection:
        titles = dict(connection.execute("SELECT openalex_id, title FROM works").fetchall())
    assert titles == {"W1": "Newer", "W2": "New work"}

    again = sync_works(pool_path, [_work(title="Newer", updated_at="2025-01-01T00:00:00")])

    assert (again.added, again.updated, again.unchanged) == (0, 0, 1)


def test_sync_works_replaces_the_topic_links_of_an_updated_work(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_works(
        pool_path,
        [_work(work_topics=[{"topic_id": "T1", "score": 0.9}, {"topic_id": "T2", "score": 0.5}])],
    )

    sync_works(
        pool_path,
        [_work(updated_at="2025-01-01T00:00:00", work_topics=[{"topic_id": "T3", "score": 0.8}])],
    )

    with Pool(pool_path).connect() as connection:
        links = [
            str(row[0])
            for row in connection.execute("SELECT topic_id FROM work_topics WHERE work_id = 'W1'")
        ]
    assert links == ["T3"]


def test_sync_works_reranks_only_the_works_it_wrote(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    scimago = tmp_path / "scimago.csv"
    scimago.write_text(SCIMAGO, encoding="utf-8")
    import_scimago(scimago, pool_path)

    report = sync_works(pool_path, [_work(updated_at="2024-06-01T00:00:00")])

    assert report.added == 1
    assert report.ranked == 1
    with Pool(pool_path).connect() as connection:
        assert (
            connection.execute(
                "SELECT best_quartile_rank FROM works WHERE openalex_id = 'W1'"
            ).fetchone()[0]
            == 1
        )


def test_a_missing_timestamp_leaves_the_stored_row_alone(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_works(pool_path, [_work(title="Stored")])

    report = sync_works(pool_path, [_work(title="No timestamp", updated_at=None)])

    assert report.unchanged == 1
    with Pool(pool_path).connect() as connection:
        assert connection.execute("SELECT title FROM works").fetchone()[0] == "Stored"


def test_cli_pool_sync_requires_exactly_one_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pool_path = str(tmp_path / "pool.db")
    inventory = str(_inventory(tmp_path / "inv.csv.gz", ["PMC1.1"]))

    assert main(["pool-sync", "--pool", pool_path]) == 2
    assert (
        main(
            [
                "pool-sync",
                "--pool",
                pool_path,
                "--pmc-inventory",
                inventory,
                "--openalex",
                inventory,
            ]
        )
        == 2
    )
    assert main(["pool-sync", "--pool", pool_path, "--openalex", inventory, "--prune"]) == 2
    assert (
        main(
            [
                "pool-sync",
                "--pool",
                pool_path,
                "--pmc-inventory",
                inventory,
                "--prune",
                "--limit",
                "1",
            ]
        )
        == 2
    )


def test_cli_pool_sync_reports_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pool_path = tmp_path / "pool.db"
    inventory = _inventory(tmp_path / "inv.csv.gz", ["PMC1.1", "PMC2.1"])

    assert main(["pool-sync", "--pool", str(pool_path), "--pmc-inventory", str(inventory)]) == 0
    capsys.readouterr()

    code = main(
        [
            "pool-sync",
            "--pool",
            str(pool_path),
            "--pmc-inventory",
            str(inventory),
            "--json",
        ]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["seen"] == 2
    assert payload["unchanged"] == 2
    assert payload["added"] == 0


def test_cli_pool_sync_reports_a_missing_inventory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "pool-sync",
            "--pool",
            str(tmp_path / "pool.db"),
            "--pmc-inventory",
            str(tmp_path / "nope.csv.gz"),
        ]
    )

    assert code == 1
    assert "pool-sync:" in capsys.readouterr().err


def test_a_duplicate_pmcid_in_one_batch_keeps_the_newest_version(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)

    first = sync_pmc_inventory(_inventory(tmp_path / "a.csv.gz", ["PMC1.1", "PMC1.2"]), pool_path)
    assert (first.added, first.updated, first.duplicate) == (1, 0, 1)
    assert _fulltext(pool_path)["PMC1"]["pmc_version"] == "PMC1.2"

    # The reversed order must not roll the row back to the older version.
    second = sync_pmc_inventory(_inventory(tmp_path / "b.csv.gz", ["PMC1.2", "PMC1.1"]), pool_path)
    assert (second.added, second.updated, second.unchanged, second.duplicate) == (0, 0, 1, 1)
    assert _fulltext(pool_path)["PMC1"]["pmc_version"] == "PMC1.2"


def test_equal_instants_spelled_differently_are_unchanged(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_works(pool_path, [_work(title="Stored", updated_at="2024-01-01T00:00:00Z")])

    offset = sync_works(pool_path, [_work(title="Offset", updated_at="2024-01-01T00:00:00+00:00")])
    zero = sync_works(pool_path, [_work(title="Z", updated_at="2024-01-01T00:00:00Z")])

    assert (offset.unchanged, offset.stale, offset.updated) == (1, 0, 0)
    assert (zero.unchanged, zero.stale, zero.updated) == (1, 0, 0)


def test_both_missing_timestamps_leave_the_stored_row(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_works(pool_path, [_work(title="Stored", updated_at=None)])

    report = sync_works(pool_path, [_work(title="Changed", updated_at=None)])

    assert report.unchanged == 1
    with Pool(pool_path).connect() as connection:
        assert connection.execute("SELECT title FROM works").fetchone()[0] == "Stored"


def test_a_duplicate_work_in_one_batch_keeps_the_newest_row(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)

    report = sync_works(
        pool_path,
        [
            _work(title="Newer", updated_at="2025-01-01T00:00:00"),
            _work(title="Older", updated_at="2024-06-01T00:00:00"),
        ],
    )

    assert (report.seen, report.added, report.updated, report.duplicate) == (2, 1, 0, 1)
    with Pool(pool_path).connect() as connection:
        assert connection.execute("SELECT title FROM works").fetchone()[0] == "Newer"


def test_limit_counts_works_not_lines_for_file_and_stdin(tmp_path: Path) -> None:
    from lise.pool_build import sync_openalex, sync_openalex_lines

    lines = [
        "not json",
        json.dumps({"id": "W1", "title": "One", "publication_year": 2024}),
        json.dumps({"id": "W2", "title": "Two", "publication_year": 2024}),
    ]
    path = tmp_path / "works.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    from_file = tmp_path / "from_file.db"
    init_pool(from_file)
    file_report = sync_openalex(path, from_file, limit=1)

    from_stdin = tmp_path / "from_stdin.db"
    init_pool(from_stdin)
    stdin_report = sync_openalex_lines(iter(lines), from_stdin, limit=1)

    assert (file_report.added, stdin_report.added) == (1, 1)


def test_a_work_written_after_its_pmcid_gets_the_flag(tmp_path: Path) -> None:
    """The catalogue may know the PMCID before it knows the work."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    from lise.pool_build import import_pmc_inventory

    import_pmc_inventory(_inventory(tmp_path / "inv.csv.gz", ["PMC1.1"]), pool_path)

    sync_works(pool_path, [_work(pmcid="PMC1", updated_at="2024-06-01T00:00:00")])

    with Pool(pool_path).connect() as connection:
        assert (
            connection.execute(
                "SELECT has_full_text FROM works WHERE openalex_id = 'W1'"
            ).fetchone()[0]
            == 1
        )


def test_changing_the_pmcid_recomputes_the_flag(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    from lise.pool_build import import_pmc_inventory

    import_pmc_inventory(_inventory(tmp_path / "inv.csv.gz", ["PMC1.1"]), pool_path)
    sync_works(pool_path, [_work(pmcid="PMC1", updated_at="2024-06-01T00:00:00")])

    sync_works(pool_path, [_work(pmcid="PMC2", updated_at="2025-06-01T00:00:00")])

    with Pool(pool_path).connect() as connection:
        assert (
            connection.execute(
                "SELECT has_full_text FROM works WHERE openalex_id = 'W1'"
            ).fetchone()[0]
            == 0
        )


def test_sync_never_relabels_or_prunes_a_host_row(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_fulltext(
        pool_path,
        [{"pmcid": "PMC7", "source": "host", "pmc_version": "PMC7.1"}],
    )

    sync_pmc_inventory(_inventory(tmp_path / "inv.csv.gz", ["PMC7.2"]), pool_path)
    row = _fulltext(pool_path)["PMC7"]
    assert row["source"] == "host"
    assert row["pmc_version"] == "PMC7.2"

    report = sync_pmc_inventory(
        _inventory(tmp_path / "gone.csv.gz", ["PMC8.1"]), pool_path, prune=True
    )

    assert (report.absent, report.pruned) == (0, 0)
    assert "PMC7" in _fulltext(pool_path)


def test_an_explicit_false_clears_the_supplement_flag(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)

    import_fulltext(pool_path, [{"pmcid": "PMC1", "source": "host", "has_supplement": True}])
    import_fulltext(pool_path, [{"pmcid": "PMC1", "source": "host"}])
    assert _fulltext(pool_path)["PMC1"]["has_supplement"] == 1

    import_fulltext(pool_path, [{"pmcid": "PMC1", "source": "host", "has_supplement": False}])
    assert _fulltext(pool_path)["PMC1"]["has_supplement"] == 0


def test_a_truncated_scan_says_so(tmp_path: Path) -> None:
    from lise.pool_build import sync_openalex

    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    report = sync_pmc_inventory(
        _inventory(tmp_path / "inv.csv.gz", ["PMC1.1", "PMC2.1", "PMC3.1"]), pool_path, limit=1
    )
    assert report.truncated is True
    assert report.as_dict()["truncated"] is True

    assert (
        sync_pmc_inventory(
            _inventory(tmp_path / "full.csv.gz", ["PMC1.1", "PMC2.1"]), pool_path
        ).truncated
        is False
    )

    works = tmp_path / "works.jsonl"
    works.write_text(
        json.dumps({"id": "W1", "title": "One", "publication_year": 2024}) + "\n",
        encoding="utf-8",
    )
    assert sync_openalex(works, pool_path, limit=1).truncated is True


def test_a_garbage_timestamp_does_not_overwrite_a_real_one(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_works(pool_path, [_work(title="Stored", updated_at="2024-01-01T00:00:00")])

    report = sync_works(pool_path, [_work(title="Garbage", updated_at="not-a-timestamp")])

    assert (report.unchanged, report.updated) == (1, 0)
    with Pool(pool_path).connect() as connection:
        assert connection.execute("SELECT title FROM works").fetchone()[0] == "Stored"


def test_cli_pool_sync_on_a_corrupt_pool_is_exit_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pool_path = tmp_path / "pool.db"
    pool_path.write_bytes(b"this is not a database")
    inventory = _inventory(tmp_path / "inv.csv.gz", ["PMC1.1"])

    code = main(["pool-sync", "--pool", str(pool_path), "--pmc-inventory", str(inventory)])

    assert code == 1
    assert "pool-sync:" in capsys.readouterr().err


def test_a_stored_row_without_a_date_wins_over_a_dated_one(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_works(pool_path, [_work(title="Stored", updated_at=None)])

    report = sync_works(pool_path, [_work(title="Dated", updated_at="2025-01-01T00:00:00")])

    assert (report.unchanged, report.updated) == (1, 0)
    with Pool(pool_path).connect() as connection:
        assert connection.execute("SELECT title FROM works").fetchone()[0] == "Stored"


def test_a_pmcid_is_normalised_before_matching(tmp_path: Path) -> None:
    from lise.pool_build import openalex_row

    row = openalex_row(
        {
            "id": "https://openalex.org/W1",
            "title": "A work",
            "publication_year": 2024,
            "ids": {"pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/pmc12345"},
        }
    )
    assert row is not None
    assert row["pmcid"] == "PMC12345"

    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    from lise.pool_build import import_pmc_inventory

    import_pmc_inventory(_inventory(tmp_path / "inv.csv.gz", ["PMC1.1"]), pool_path)
    sync_works(pool_path, [_work(pmcid="pmc1", updated_at="2024-06-01T00:00:00")])

    with Pool(pool_path).connect() as connection:
        stored = connection.execute("SELECT pmcid, has_full_text FROM works").fetchone()
    assert tuple(stored) == ("PMC1", 1)


def test_the_catalogue_is_wal_so_a_reader_can_work_during_a_sync(tmp_path: Path) -> None:
    import sqlite3

    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)

    with sqlite3.connect(pool_path) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_limit_and_batch_must_be_positive(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    inventory = _inventory(tmp_path / "inv.csv.gz", ["PMC1.1"])

    with pytest.raises(ValueError, match="limit must be at least 1"):
        sync_pmc_inventory(inventory, pool_path, limit=0)
    with pytest.raises(ValueError, match="batch must be at least 1"):
        sync_pmc_inventory(inventory, pool_path, batch=0)
    with pytest.raises(ValueError, match="batch must be at least 1"):
        sync_works(pool_path, [_work()], batch=0)


def test_cli_rejects_a_non_positive_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    inventory = _inventory(tmp_path / "inv.csv.gz", ["PMC1.1"])

    code = main(
        [
            "pool-sync",
            "--pool",
            str(tmp_path / "pool.db"),
            "--pmc-inventory",
            str(inventory),
            "--limit",
            "0",
        ]
    )

    assert code == 2
    assert "--limit must be at least 1" in capsys.readouterr().err

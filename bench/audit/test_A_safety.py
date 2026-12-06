"""A — reproducibility of data and provenance guarantees (30-40 case audit)."""

from __future__ import annotations

import json
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from conftest import (
    AUDIT,
    JATS_FIXTURE,
    copy_corpus,
    corpus_path,
    fake_client,
    file_store,
    metadata,
    run_cli,
    write_inventory,
)

from lise.artifacts import FileArtifactStore, normalize_text, sha256_of
from lise.ingest.bookmark import bookmark_path
from lise.ingest.license import LicensePolicy
from lise.ingest.pmc_s3 import PmcOaImporter
from lise.ingest.records import parse_source_id
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper, ValidationError, citation_token
from lise.service import (
    add_evidence,
    attach_claim,
    attach_paper,
    citecheck,
    create_hypothesis,
)

BODY = JATS_FIXTURE.read_bytes()


def _counts(db: Path) -> tuple[int, int]:
    con = sqlite3.connect(db)
    papers = int(
        con.execute("SELECT count(*) FROM corpus_entities WHERE kind='paper'").fetchone()[0]
    )
    claims = int(
        con.execute("SELECT count(*) FROM corpus_entities WHERE kind='claim'").fetchone()[0]
    )
    con.close()
    return papers, claims


def _integrity(db: Path) -> tuple[list[str], list[str]]:
    """Orphan artifacts and papers that declare no text."""
    con = sqlite3.connect(db)
    rows = con.execute("SELECT id, payload FROM corpus_entities WHERE kind='paper'").fetchall()
    declared: set[str] = set()
    textless: list[str] = []
    for pid, payload in rows:
        data = json.loads(payload)
        for key in ("artifact_sha256", "artifact_map_sha256"):
            if data.get(key):
                declared.add(data[key])
        if not data.get("artifact_sha256"):
            textless.append(pid)
    artifacts = {row[0] for row in con.execute("SELECT sha256 FROM corpus_artifacts")}
    con.close()
    return sorted(artifacts - declared), sorted(textless)


def _paper_of(db: Path, pmcid: str) -> tuple[str, dict]:
    con = sqlite3.connect(db)
    row = con.execute(
        "SELECT e.id, e.payload FROM corpus_entities e JOIN paper_identifiers p"
        " ON p.paper_id=e.id WHERE p.scheme='pmcid' AND p.value=?",
        (pmcid,),
    ).fetchone()
    con.close()
    assert row is not None, pmcid
    return row[0], json.loads(row[1])


def _claim_evidence(db: Path, pmcid: str = "PMC11547919", *, quote: str | None = None):
    kernel = SqliteKernel(db)
    pid, payload = _paper_of(db, pmcid)
    store = file_store(db)
    text = normalize_text(store.get(payload["artifact_sha256"]))
    if quote is None:
        start = text.find("Methods") + 100
        start = max(0, min(start, len(text) - 120))
        quote = text[start : start + 100]
        start = text.find(quote)
    else:
        start = text.find(quote)
        if start < 0:
            start = max(0, min(text.find("Methods") + 100, len(text) - len(quote)))
            quote = text[start : start + len(quote)]
    claim = Claim(
        text="audit claim",
        paper_id=pid,
        locator="sec:audit/p:1",
        quote=quote,
        quote_offsets=(start, start + len(quote)),
        citation_token=citation_token(pid, (start, start + len(quote)), quote),
    )
    cid = attach_claim(kernel, claim, session_id="audit", artifact_store=store)
    hid = create_hypothesis(kernel, "audit hypothesis", session_id="audit")
    add_evidence(kernel, hid, cid, justification="audit", session_id="audit")
    kernel.close()
    return hid, cid, pid


def test_A01_sigkill_mid_import_leaves_no_orphan_and_replays(tmp_path, expect):
    """SIGKILL between chunks: no orphan artifact, no textless paper, bookmark never ahead; replay completes."""
    expect(
        "after SIGKILL: bookmark <= corpus truth, no orphan artifact, no textless paper; resume finishes 2/2"
    )
    db = copy_corpus("hyd2", tmp_path)
    baseline, _ = _counts(db)
    # The two bodies come from the rebuilt corpus cache, not a path in the
    # developer's checkout: the crash child replays exactly this corpus.
    caches = corpus_path("hyd2") / "cache"
    x1 = caches / "pmc13661952.full.xml"
    x2 = caches / "pmc13716009.full.xml"
    assert x1.exists() and x2.exists()
    kill = subprocess.run(
        [sys.executable, str(AUDIT / "child_crash.py"), str(db), str(x1), str(x2), "kill"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert kill.returncode == -signal.SIGKILL, (kill.returncode, kill.stderr[-500:])
    mid, _ = _counts(db)
    assert mid == baseline + 1, (
        f"expected exactly one committed paper after crash, got {mid - baseline}"
    )
    orphans, textless = _integrity(db)
    assert not orphans and not textless, (orphans, textless)
    qcon = sqlite3.connect(str(bookmark_path(db)))
    statuses = sorted(
        row[0] for row in qcon.execute("SELECT status FROM items WHERE run_id='crash-run'")
    )
    qcon.close()
    assert statuses == ["attached", "pending"], statuses  # bookmark not ahead of truth
    replay = subprocess.run(
        [sys.executable, str(AUDIT / "child_crash.py"), str(db), str(x1), str(x2), "full"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert replay.returncode == 0, replay.stderr[-800:]
    final, _ = _counts(db)
    assert final == baseline + 2, final - baseline
    orphans, textless = _integrity(db)
    assert not orphans and not textless, (orphans, textless)
    qcon = sqlite3.connect(str(bookmark_path(db)))
    assert sorted(
        row[0] for row in qcon.execute("SELECT status FROM items WHERE run_id='crash-run'")
    ) == ["attached", "attached"]
    qcon.close()


def test_A02_missing_artifact_file_is_fail_closed_and_resume_repeatable(tmp_path, expect):
    """Deleted artifact file: citecheck must not verify; repeat with the file restored is clean."""
    expect(
        "citecheck ok=True -> artifact_missing when file deleted -> ok=True again after restore; no claim changes"
    )
    db = copy_corpus("hyd2", tmp_path)
    hid, _cid, _pid = _claim_evidence(db)
    kernel = SqliteKernel(db)
    assert citecheck(kernel, hid, artifact_store=file_store(db)).ok
    kernel.close()
    _, payload = _paper_of(db, "PMC11547919")
    sha = payload["artifact_sha256"]
    path = Path(str(db) + ".artifacts") / sha[:2] / (sha + ".txt.gz")
    backup = tmp_path / "saved.gz"
    shutil.copy2(path, backup)
    path.unlink()
    kernel = SqliteKernel(db)
    report = citecheck(kernel, hid, artifact_store=file_store(db))
    assert not report.ok and any("missing" in p for p in report.problems), report.problems
    kernel.close()
    shutil.copy2(backup, path)
    kernel = SqliteKernel(db)
    assert citecheck(kernel, hid, artifact_store=file_store(db)).ok
    kernel.close()
    assert _counts(db)[1] == 1


def test_A03_swapped_artifact_bytes_are_caught_by_digest(tmp_path, expect):
    """Same digest in DB, different bytes on disk: both attach_claim and citecheck refuse."""
    expect("attach_claim raises digest mismatch; citation_outcome reports artifact_digest_mismatch")
    db = copy_corpus("hyd2", tmp_path)
    hid, _cid, pid = _claim_evidence(db)
    _, payload = _paper_of(db, "PMC11547919")
    sha = payload["artifact_sha256"]
    path = Path(str(db) + ".artifacts") / sha[:2] / (sha + ".txt.gz")
    import gzip

    path.write_bytes(gzip.compress(b"totally different article text" * 10, mtime=0))
    kernel = SqliteKernel(db)
    report = citecheck(kernel, hid, artifact_store=file_store(db))
    assert not report.ok and any("digest" in p for p in report.problems), report.problems
    claim = Claim(
        text="other claim",
        paper_id=pid,
        locator="sec:x/p:1",
        quote="totally different article text"[:12],
        quote_offsets=(0, 12),
        citation_token=citation_token(pid, (0, 12), "totally different article text"[:12]),
    )
    with pytest.raises(ValidationError, match="digest"):
        attach_claim(kernel, claim, session_id="audit", artifact_store=file_store(db))
    kernel.close()
    assert _counts(db)[1] == 1


def test_A04_license_gate_s3_metadata(tmp_path, expect):
    """CC BY-NC excluded by default, admitted with flag; unknown license stays closed."""
    expect("NC -> skipped_license; NC + allow -> attached; unknown -> skipped_license")
    for license_code, allow, wanted in [
        ("CC BY-NC 4.0", False, "skipped_license"),
        ("CC BY-NC 4.0", True, "attached"),
        ("TDM", False, "skipped_license"),
        ("CC BY 4.0", False, "attached"),
    ]:
        with SqliteKernel(tmp_path / f"{license_code[:6]}-{allow}.db") as kernel:
            client, calls = fake_client(
                lambda request, code=license_code: (
                    metadata(license_code=code) if "/metadata/" in request.url else BODY
                )
            )
            importer = PmcOaImporter(
                kernel,
                FileArtifactStore(tmp_path / "arts"),
                client,
                policy=LicensePolicy(allow_non_commercial=allow),
            )
            report = importer.import_versions(["PMC1.1"], session_id="s1")
            assert getattr(report, wanted) == 1, (license_code, allow, report.as_dict())
            if wanted == "attached":
                assert kernel.corpus().resolve_paper({"pmcid": "PMC1"}) is not None
            else:
                assert not any(r.url.endswith(".xml") for r in calls)


def test_A05_retraction_metadata_excludes_new_papers_and_new_claims(tmp_path, expect):
    """Retracted version never enters; a retracted paper refuses new claims."""
    expect("skipped_retracted, zero body requests; attach_claim to retracted paper raises")
    with SqliteKernel(tmp_path / "r.db") as kernel:
        client, calls = fake_client(lambda request: metadata(is_retracted=True))
        report = PmcOaImporter(
            kernel, FileArtifactStore(tmp_path / "arts"), client
        ).import_versions(["PMC1.1"], session_id="s1")
        assert report.skipped_retracted == 1 and report.attached == 0
        assert not any(r.url.endswith(".xml") for r in calls)
        paper = Paper(
            title="Retracted",
            authors=("A",),
            year=2024,
            pmid="999991",
            is_retracted=True,
            retraction_checked_at="2026-01-01",
        )
        pid = attach_paper(kernel, paper, session_id="s1")
        claim = Claim(
            text="x",
            paper_id=pid,
            locator="p:1",
            quote="x",
            quote_offsets=(0, 1),
            citation_token=citation_token(pid, (0, 1), "x"),
        )
        with pytest.raises(ValidationError, match="retracted"):
            attach_claim(kernel, claim, session_id="s1")


def test_A06_path_traversal_ids_and_uri(tmp_path, expect):
    """Traversal-shaped local ids are refused; artifact_uri is inert (content-addressed store)."""
    expect("local id with ../ or / rejected; no file created outside the artifacts root")
    for raw in ("../../etc", "local:../../etc", "local:a/b", "local:..", "local:/etc/passwd"):
        with pytest.raises((ValueError, ValidationError)):
            parse_source_id(raw)
    db = tmp_path / "t.db"
    outside = tmp_path / "pwned"
    with SqliteKernel(db) as kernel:
        root = tmp_path / "arts"
        root.mkdir()
        digest = sha256_of(normalize_text("real text"))
        paper = Paper(
            title="T",
            authors=("A",),
            year=2024,
            local_id="safe-id",
            artifact_sha256=digest,
            artifact_uri=f"file://{outside}/../../etc/passwd",
        )
        pid = attach_paper(
            kernel,
            paper,
            session_id="s",
            artifact_store=FileArtifactStore(root),
            artifact_text="real text",
        )
        assert kernel.corpus().get(pid).payload["artifact_sha256"] == digest
    assert not outside.exists(), "an artifact_uri wrote outside the store"
    assert not (tmp_path.parent / "etc").exists()


def test_A07_oversized_payload_and_giant_quote_leave_no_partial_write(tmp_path, expect):
    """4 KiB payload ceiling and 2000-char quote ceiling are enforced before any write."""
    expect("ValidationError for >4KiB payload and >2000-char quote; paper/claim counts unchanged")
    db = tmp_path / "s.db"
    with SqliteKernel(db) as kernel:
        paper = Paper(title="T", authors=("A",), year=2024, pmid="1000001")
        pid = attach_paper(kernel, paper, session_id="s")
        before = _counts(db)
        with pytest.raises(ValidationError):
            attach_paper(
                kernel,
                Paper(title="T2", authors=("A",), year=2024, pmid="1000002", abstract="x" * 5000),
                session_id="s",
            )
        with pytest.raises(ValidationError):
            claim = Claim(
                text="x" * 5000,
                paper_id=pid,
                locator="p:1",
                quote="q" * 2100,
                quote_offsets=(0, 2100),
            )
            attach_claim(kernel, claim, session_id="s")
        assert _counts(db) == before


def test_A08_sql_injection_via_cli_filters_is_parameter_only(tmp_path, expect):
    """SQL-shaped CLI filters do not execute and do not alter the corpora."""
    expect(
        "nonzero/empty result, DB row counts and schema unchanged for pool-query, list, hydrate --dry-run"
    )
    pool = copy_corpus("pool", tmp_path, "poolcopy")
    db = copy_corpus("real", tmp_path, "realcopy")
    before = _counts(db)
    payloads = ["' OR 1=1 --", "x'; DROP TABLE works; --", "1 UNION SELECT * FROM works"]
    for bad in payloads:
        r1 = run_cli(["pool-query", "--pool", pool, "--work-topic", bad, "--json"])
        assert r1.returncode == 0, r1.stderr[-400:]
        assert json.loads(r1.stdout or "[]") == [], r1.stdout[:300]
        r2 = run_cli(["list", "--db", db, "--before-id", bad])
        assert r2.returncode != 0 and "unknown before_id" in r2.stderr, (
            r2.returncode,
            r2.stderr[:300],
        )
        absent = tmp_path / "absent.db"
        r3 = run_cli(
            [
                "hydrate",
                "--pool",
                pool,
                "--db",
                absent,
                "--session",
                "s",
                "--domain",
                bad,
                "--dry-run",
                "--json",
            ]
        )
        assert r3.returncode == 0 and not absent.exists(), (
            r3.returncode,
            r3.stdout[:300],
            r3.stderr[:300],
        )
    con = sqlite3.connect(db)
    assert con.execute("SELECT count(*) FROM sqlite_master WHERE name='works'").fetchone()[0] == 0
    con.close()
    assert _counts(db) == before


def test_A09_second_writer_hits_lock_without_corruption(tmp_path, expect):
    """Two writers: the loser fails on BEGIN IMMEDIATE; committed data stays readable."""
    expect(
        "child exits nonzero with 'database is locked' while parent holds the write lock; corpus intact"
    )
    writer = AUDIT / "child_writer.py"
    db = tmp_path / "w.db"

    ready = tmp_path / "writer-ready"

    def hold():
        with SqliteKernel(db) as k, k.write_transaction():
            ready.write_text("locked")
            time.sleep(12.0)

    with SqliteKernel(db) as k:
        k.corpus().add_topic("t", title="T", question="Q", created_at="2026-01-01")
    t = threading.Thread(target=hold)
    t.start()
    for _ in range(100):
        if ready.exists():
            break
        time.sleep(0.05)
    assert ready.exists(), "parent never acquired the write lock"
    child = subprocess.run(
        [sys.executable, str(writer), str(db), str(ready)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    t.join()
    assert child.returncode != 0 and "locked" in child.stderr, (
        child.returncode,
        child.stderr[-500:],
    )
    with SqliteKernel(db) as k:
        assert k.corpus().get_topic("t") is not None
        assert k.corpus().resolve_paper({"pmid": "424242"}) is None


def test_A10_pool_sync_prune_guards_and_host_rows(tmp_path, expect):
    """Empty inventory + prune and limit + prune refuse; prune removes only pmc-oa rows."""
    expect("ValueError twice; then absent=1, pruned=1, host row survives; repeat changes nothing")
    from lise.pool_build import sync_pmc_inventory

    pool = copy_corpus("pool", tmp_path, "poolcopy")
    empty = tmp_path / "empty.csv.gz"
    write_inventory(empty, [])
    with pytest.raises(ValueError, match="no versions"):
        sync_pmc_inventory(empty, pool, prune=True)
    one = tmp_path / "one.csv.gz"
    write_inventory(one, ["PMC11547919.1", "PMC13656753.1"])
    with pytest.raises(ValueError, match="truncated"):
        sync_pmc_inventory(one, pool, prune=True, limit=1)
    con = sqlite3.connect(pool)
    con.execute(
        "INSERT INTO fulltext(pmcid, source, pmc_version) VALUES ('PMC9999','host','PMC9999.1')"
    )
    con.commit()
    con.close()
    report = sync_pmc_inventory(one, pool, prune=True)
    assert (report.absent, report.pruned) == (1, 1), report.as_dict()
    con = sqlite3.connect(pool)
    assert con.execute("SELECT source FROM fulltext WHERE pmcid='PMC9999'").fetchone()[0] == "host"
    assert (
        con.execute("SELECT pmc_version FROM fulltext WHERE pmcid='PMC13656753'").fetchone()[0]
        == "PMC13656753.1"
    )
    con.close()
    again = sync_pmc_inventory(one, pool, prune=True)
    assert (again.added, again.updated, again.pruned) == (0, 0, 0), again.as_dict()

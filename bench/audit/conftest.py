"""Adversarial audit harness: read-only copies of the real corpora."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from bench.corpora.loader import ensure_corpus
from lise.artifacts import FileArtifactStore
from lise.ingest.bookmark import BookmarkQueue
from lise.ingest.http import HostPolicy, HttpClient, RawResponse

#: A case name maps to the offline corpus rebuilt from committed bytes and to
#: the database file inside it. "real" still means the current canonical text,
#: which the old recorded corpus called real2 — the case names do not change.
CORPUS_IDS = {
    "real": "audit_real",
    "real2": "audit_real",
    "hyd2": "audit_hyd",
    "pool": "audit_pool",
}
SOURCE_NAMES = {"real": "real2", "real2": "real2", "hyd2": "hyd2", "pool": "pool"}
#: The harness lives in the repository; its corpora are scratch data beside it.
AUDIT = Path(__file__).resolve().parent
RESULTS = AUDIT / "results.jsonl"
REPO = Path(__file__).resolve().parents[2]
GOLDEN = REPO / "bench/golden/real/facets.json"
JATS_FIXTURE = REPO / "tests/fixtures/jats_article.xml"
S3_HOST = "pmc-oa-opendata.s3.amazonaws.com"
NOW = datetime(2026, 1, 2, tzinfo=UTC)

_EXPECT: dict[str, str] = {}
_OUTCOME: dict[str, dict[str, Any]] = {}


def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every audit case must run offline; a real transport is a failure."""
    import socket

    def blocked(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("bench/audit must not open a socket")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_network(monkeypatch)


@pytest.fixture
def expect(request: pytest.FixtureRequest):
    def record(text: str) -> None:
        _EXPECT[request.node.name] = text

    return record


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.when != "call":
        return
    name = report.nodeid.split("::")[-1]
    rec = _OUTCOME.setdefault(name, {})
    rec["outcome"] = report.outcome
    if report.failed:
        rec["failure"] = str(report.longrepr)[-2000:]


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    lines = []
    for name, rec in _OUTCOME.items():
        lines.append(
            json.dumps({"case": name, "expected": _EXPECT.get(name, ""), **rec}, ensure_ascii=False)
        )
    RESULTS.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n[AUDIT] results -> {RESULTS} ({len(lines)} cases)")


def _backup(src: Path, dst: Path) -> None:
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    target = sqlite3.connect(dst)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()
    con = sqlite3.connect(dst)
    con.execute("PRAGMA journal_mode=DELETE")
    con.close()


def corpus_path(name: str) -> Path:
    """Directory of the corpus behind an audit case name (built on demand)."""
    return ensure_corpus(CORPUS_IDS[name])


def audit_expect(name: str, key: str) -> int:
    """A committed builder expectation, so cases never hard-code recorded numbers."""
    from bench.corpora.loader import entry

    return int(entry(CORPUS_IDS[name])["expect"][key])


def copy_corpus(name: str, tmp_path: Path, label: str | None = None) -> Path:
    """Copy a rebuilt corpus (and sidecars) into tmp_path; never touch the cache."""
    source = corpus_path(name)
    origin = SOURCE_NAMES[name]
    destination = tmp_path / (label or name)
    destination.mkdir(parents=True, exist_ok=True)
    db = destination / f"{name}.db"
    _backup(source / f"{origin}.db", db)
    for suffix in (".artifacts",):
        src = source / f"{origin}.db{suffix}"
        if src.exists():
            shutil.copytree(src, db.parent / f"{db.name}{suffix}")
    for suffix, _ext in ((".http-cache.db", ".db"), (".bookmark.db", ".db")):
        src = source / f"{origin}.db{suffix}"
        if src.exists():
            _backup(src, Path(str(db) + suffix))
    bookmark = Path(str(db) + ".bookmark.db")
    if bookmark.exists():
        BookmarkQueue(bookmark).close()
    con = sqlite3.connect(db)
    try:
        has_arts = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='corpus_artifacts'"
        ).fetchone()
        if not has_arts:
            con.close()
            return db
        root = Path(str(db) + ".artifacts")
        for sha, uri in con.execute("SELECT sha256, uri FROM corpus_artifacts").fetchall():
            suffix = ".bin" if uri.endswith(".bin") else ".txt.gz"
            new = root / sha[:2] / f"{sha}{suffix}"
            con.execute("UPDATE corpus_artifacts SET uri=? WHERE sha256=?", (f"file://{new}", sha))
        con.commit()
    finally:
        con.close()
    return db


def file_store(db: Path) -> FileArtifactStore:
    return FileArtifactStore(Path(str(db) + ".artifacts"))


def fake_client(
    respond: Any,
    *,
    host: str = S3_HOST,
    retries: int = 0,
    statuses: tuple[int, ...] = (200,),
    **kw: Any,
):
    """A client whose transport answers from a function; every call is counted."""
    calls: list[Any] = []

    def transport(request: Any) -> RawResponse:
        calls.append(request)
        result = respond(request)
        if isinstance(result, RawResponse):
            return result
        if isinstance(result, tuple):
            status, body = result
        else:
            status, body = 200, result
        return RawResponse(status=status, headers=kw.get("headers", {}), body=body, url=request.url)

    client = HttpClient(
        policies=[HostPolicy(host, min_interval=0.0, retries=retries)],
        transport=transport,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now=lambda: NOW,
        max_bytes=kw.get("max_bytes", 8 * 1024 * 1024),
    )
    return client, calls


def metadata(version: str = "PMC1.1", **changes: Any) -> bytes:
    pmcid = str(changes.get("pmcid") or version.split(".")[0])
    data: dict[str, Any] = {
        "pmcid": pmcid,
        "version": int(version.rsplit(".", 1)[1]) if "." in version else 1,
        "pmid": int(pmcid.removeprefix("PMC")) if pmcid.removeprefix("PMC").isdigit() else 1,
        "doi": f"10.1000/{pmcid.lower()}",
        "title": "A fixture article",
        "citation": "Journal. 2024 Mar;1(1):1-2.",
        "is_pmc_openaccess": True,
        "is_manuscript": False,
        "is_retracted": False,
        "license_code": "CC BY",
        "xml_url": f"s3://pmc-oa-opendata/{version}/{version}.xml?md5=abc",
    }
    data.update(changes)
    return json.dumps(data).encode("utf-8")


def write_inventory(path: Path, versions: list[str]) -> None:
    import gzip

    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        for version in versions:
            handle.write(
                f'"pmc-oa-opendata","metadata/{version}.json","2026-01-08T11:47:59.000Z","f25d"\n'
            )


def golden() -> dict[str, Any]:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def run_cli(
    argv: list[str], *, timeout: int = 120, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            str(REPO / ".venv/bin/python"),
            "-c",
            "import sys; from lise.cli import main; raise SystemExit(main(sys.argv[1:]))",
            *map(str, argv),
        ],
        cwd=AUDIT,
        capture_output=True,
        text=True,
        timeout=timeout,
    )

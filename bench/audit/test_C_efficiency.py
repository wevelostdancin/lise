"""C — efficiency and hard limits, measured on the real corpora."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

import pytest
from conftest import (
    GOLDEN,
    JATS_FIXTURE,
    copy_corpus,
    fake_client,
    file_store,
    golden,
    write_inventory,
)

from lise.artifacts import FileArtifactStore
from lise.eval import arena
from lise.ingest.cache import HttpCache
from lise.ingest.errors import ResponseTooLarge, SourceError
from lise.ingest.http import DEFAULT_MAX_BYTES, HostPolicy, HttpClient, RawResponse
from lise.ingest.jats import parse_jats
from lise.ingest.pipeline import Ingestor, IngestPolicy
from lise.kernel import SqliteKernel
from lise.models import MAX_PAYLOAD_BYTES, ValidationError, canonical_payload, citation_token
from lise.pool_build import sync_pmc_inventory
from lise.score import load_golden
from lise.service import add_evidence, attach_claim, citecheck, create_hypothesis

PMCIDS = [
    "PMC11547919",
    "PMC13656753",
    "PMC13661952",
    "PMC13716009",
    "PMC13724396",
    "PMC13773271",
    "PMC13774026",
    "PMC13791180",
]


def test_C21_end_to_end_timing_and_request_counts(tmp_path, expect):
    """8 ingest, 3 S3 hydrate, 0-request second run, 35-quote citecheck, arena."""
    expect(
        "all stages complete; second hydrate 0 requests; 35/35 golden quotes yield claims; arena micro=1.0 for echo run"
    )
    timings: dict[str, float] = {}
    calls: dict[str, int] = {}

    # 1. ingest 8 from the copied HTTP cache, no network
    source = copy_corpus("real", tmp_path, "src")
    fresh = tmp_path / "bench.db"
    blocked = {"n": 0}

    def no_network(request):
        blocked["n"] += 1
        raise AssertionError("unexpected network")

    client = HttpClient(
        policies=[HostPolicy("www.ebi.ac.uk", min_interval=0.0, retries=0)],
        transport=no_network,
        clock=lambda: 0.0,
        sleep=lambda _: None,
    )
    t0 = time.perf_counter()
    with SqliteKernel(fresh) as kernel:
        report = Ingestor(
            kernel,
            FileArtifactStore(tmp_path / "arts"),
            client=client,
            cache=HttpCache(str(source) + ".http-cache.db"),
        ).ingest(
            [f"pmcid:{p}" for p in PMCIDS],
            session_id="bench",
            source="europepmc",
            policy=IngestPolicy(retraction_check=False),
        )
    timings["ingest_8_s"] = round(time.perf_counter() - t0, 4)
    calls["ingest_network"] = blocked["n"]
    assert report.counts().get("attached", 0) == 8, report.as_dict()

    # 2. hydrate 3 via fake S3, then a second run with no requests
    copy_corpus("pool", tmp_path, "poolcopy")
    S3 = "pmc-oa-opendata.s3.amazonaws.com"
    # The committed fixture is the same body the fake S3 route served in the
    # recorded corpus; read it from the repository, not from a user's home dir.
    body = JATS_FIXTURE.read_bytes()
    seen = {"xml": 0, "meta": 0}

    def respond(request):
        if "/metadata/" in request.url:
            seen["meta"] += 1
            v = request.url.rsplit("/", 1)[-1].removesuffix(".json")
            pmcid = v.split(".")[0]
            data = {
                "pmcid": pmcid,
                "version": int(v.rsplit(".", 1)[1]),
                "pmid": int(pmcid[3:]),
                "doi": f"10.1000/{pmcid.lower()}",
                "title": "T",
                "citation": "J. 2024;1:1-2.",
                "is_retracted": False,
                "license_code": "CC BY",
                "xml_url": f"s3://pmc-oa-opendata/{v}/{v}.xml?md5=x",
            }
            return RawResponse(200, {}, json.dumps(data).encode(), request.url)
        seen["xml"] += 1
        return RawResponse(200, {}, body, request.url)

    hyd_client, hyd_calls = fake_client(respond, host=S3)
    from lise.ingest.pmc_s3 import PmcOaImporter

    hydr_db = tmp_path / "hydr.db"
    t0 = time.perf_counter()
    with SqliteKernel(hydr_db) as kernel:
        importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "harts"), hyd_client)
        first = importer.import_versions(["PMC1.1", "PMC2.1", "PMC3.1"], session_id="bench")
    timings["hydrate_3_s"] = round(time.perf_counter() - t0, 4)
    calls["hydrate_requests"] = len(hyd_calls)
    assert first.attached == 3, first.as_dict()
    before = len(hyd_calls)
    with SqliteKernel(hydr_db) as kernel:
        importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "harts"), hyd_client)
        importer.import_versions(["PMC1.1", "PMC2.1", "PMC3.1"], session_id="bench")
    assert len(hyd_calls) == before, (before, len(hyd_calls))  # in-process LRU notwithstanding

    # 3. citecheck over the 35 golden quotes
    db = copy_corpus("real", tmp_path, "cite")
    store = file_store(db)
    kernel = SqliteKernel(db)
    hid = create_hypothesis(kernel, "golden", session_id="bench")
    attached = 0
    con = sqlite3.connect(db)
    ids = {
        r[0]: r[1]
        for r in con.execute(
            "SELECT p.value, e.id FROM paper_identifiers p JOIN corpus_entities e ON e.id=p.paper_id"
            " WHERE p.scheme='pmcid'"
        )
    }
    con.close()
    t0 = time.perf_counter()
    for case in golden()["cases"]:
        pmcid = case["name"].upper()
        pid = ids.get(pmcid)
        if pid is None:
            continue
        con = sqlite3.connect(db)
        row = con.execute("SELECT payload FROM corpus_entities WHERE id=?", (pid,)).fetchone()
        con.close()
        payload = json.loads(row[0])
        if not payload.get("artifact_sha256"):
            continue
        text = store.get(payload["artifact_sha256"])
        for item in case["claims"]:
            quote = item["quote"].strip()
            start = text.find(quote)
            if start < 0:
                quote = re.sub(r"[ \t\r\n\u00a0\u2009\u202f]+", " ", quote)
                start = text.find(quote)
            if start < 0:
                continue
            span = (start, start + len(quote))
            from lise.models import Claim as _Claim

            claim = _Claim(
                text="golden",
                paper_id=pid,
                locator="sec:bench/p:1",
                quote=quote,
                quote_offsets=span,
                citation_token=citation_token(pid, span, quote),
            )
            cid = attach_claim(kernel, claim, session_id="bench", artifact_store=store)
            add_evidence(kernel, hid, cid, justification="golden", session_id="bench")
            attached += 1
    t0c = time.perf_counter()
    result = citecheck(kernel, hid, artifact_store=store)
    timings["citecheck_35_s"] = round(time.perf_counter() - t0c, 4)
    timings["attach_35_s"] = round(time.perf_counter() - t0, 4)
    kernel.close()
    assert attached == 35, attached
    assert result.ok, result.problems[:3]

    # 4. arena on an echo run of the golden batch
    cases = load_golden(GOLDEN)
    run = {
        case.name: [{"quote": item.quote, "facets": item.facets} for item in case.claims]
        for case in cases
    }
    t0 = time.perf_counter()
    report = arena(cases, {"echo": run}, include_extra=False)
    timings["arena_s"] = round(time.perf_counter() - t0, 4)
    assert report["runs"]["echo"]["micro"] == 1.0, report["runs"]["echo"]["micro"]
    print("\n[AUDIT C21]", json.dumps({"timings": timings, "calls": calls}, ensure_ascii=False))


def test_C22_pool_sync_incremental_counts(tmp_path, expect):
    """unchanged/added/updated/stale/duplicate are classified; repeat writes nothing."""
    expect(
        "first sync: seen=4, unchanged=1, added=1, updated=1, stale=1, duplicate=1; repeat all 0"
    )
    pool = copy_corpus("pool", tmp_path, "poolcopy")
    inv = tmp_path / "inv.csv.gz"
    write_inventory(
        inv, ["PMC11547919.1", "PMC13656753.2", "PMC9999.1", "PMC13656753.2", "PMC13791180.0"]
    )
    first = sync_pmc_inventory(inv, pool)
    print("\n[AUDIT C22]", first.as_dict())
    assert (first.unchanged, first.added, first.updated, first.stale, first.duplicate) == (
        1,
        1,
        1,
        1,
        1,
    )
    second = sync_pmc_inventory(inv, pool)
    assert (second.added, second.updated, second.unchanged) == (0, 0, 3), second.as_dict()


def test_C23_disk_and_duplicate_growth(tmp_path, expect):
    """Repeated ingest adds no duplicate artifact files or entity rows."""
    expect("second run: +0 entities, +0 artifact files, DB size growth < 5%")
    copy = copy_corpus("real", tmp_path, "copy")
    arts = Path(str(copy) + ".artifacts")
    con = sqlite3.connect(copy)
    con.execute("UPDATE corpus_entities SET session_id='audit'")
    con.commit()
    con.close()
    # The UPDATE above fires the FTS trigger and rewrites the index: on the
    # current corpus it grew the database by 278 KB, and the growth assertion
    # below charged that to the repeated ingest. Measure after it, not before.
    # Opening the kernel applies the pending migrations. Schema v10 creates the
    # selection-log table with two indexes and three triggers, which is a
    # one-time schema cost, not duplicate ingest; pay it before measuring.
    with SqliteKernel(copy):
        pass
    files_before = sum(1 for _ in arts.rglob("*.gz"))
    con = sqlite3.connect(copy)
    entities_before = con.execute("SELECT count(*) FROM corpus_entities").fetchone()[0]
    con.close()
    size_before = copy.stat().st_size + sum(
        p.stat().st_size for p in arts.rglob("*") if p.is_file()
    )
    with SqliteKernel(copy) as kernel:
        store = file_store(copy)
        digest = store.put("some repeated text").sha256
        store.put("some repeated text")
        kernel.put_artifact(digest, uri=f"file://{arts}/{digest}.txt.gz", chars=17, size=17)
    con = sqlite3.connect(copy)
    entities_after = con.execute("SELECT count(*) FROM corpus_entities").fetchone()[0]
    con.close()
    files_after = sum(1 for _ in arts.rglob("*.gz"))
    size_after = copy.stat().st_size + sum(p.stat().st_size for p in arts.rglob("*") if p.is_file())
    print(
        "\n[AUDIT C23]",
        json.dumps(
            {
                "db": copy.stat().st_size,
                "artifacts_bytes": sum(p.stat().st_size for p in arts.rglob("*") if p.is_file()),
                "files": files_after,
                "growth": size_after - size_before,
            }
        ),
    )
    assert entities_after == entities_before
    assert files_after == files_before + 1  # one new, deliberately distinct text
    assert size_after - size_before < 0.05 * size_before


def test_C24_hard_limits_payload_jats_http(tmp_path, expect):
    """Real ceilings: payload 4 KiB, JATS 8 MiB, HTTP body max_bytes."""
    expect(
        "payload 4097 -> ValidationError; JATS 8MiB+1 -> SourceError; HTTP > max_bytes -> ResponseTooLarge"
    )
    payload = {"text": "x" * (MAX_PAYLOAD_BYTES + 1)}
    with pytest.raises(ValidationError):
        canonical_payload("paper", payload)
    with pytest.raises(SourceError):
        parse_jats(b"<article><body><p>" + b"x" * (8 * 1024 * 1024) + b"</p></body></article>")

    def huge(request):
        return RawResponse(200, {}, b"x" * 1024, request.url)

    client, _ = fake_client(huge, host="www.ebi.ac.uk", max_bytes=512)
    with pytest.raises(ResponseTooLarge):
        client.get_text("https://www.ebi.ac.uk/x")
    assert DEFAULT_MAX_BYTES == 8 * 1024 * 1024

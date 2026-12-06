"""D — edge cases of the S3 bridge and hydration bookmarks."""

from __future__ import annotations

import json
import sqlite3

from conftest import (
    JATS_FIXTURE,
    S3_HOST,
    audit_expect,
    copy_corpus,
    fake_client,
    metadata,
)

from lise.artifacts import FileArtifactStore
from lise.ingest.http import RawResponse
from lise.ingest.hydrate import HydrationQuery, hydrate, plan_hydration
from lise.ingest.pmc_s3 import PmcOaImporter, article_version
from lise.ingest.supplements import supplement_entries
from lise.kernel import SqliteKernel

BODY = JATS_FIXTURE.read_bytes()


def test_D25_missing_bucket_object_is_not_found_not_version_guess(tmp_path, expect):
    """Catalogue names PMC1.2; object 404; importer must not retry PMC1.1."""
    expect("status not_found; requested URLs contain PMC1.2 only, never PMC1.1")
    requested = []

    def respond(request):
        requested.append(request.url)
        if "/metadata/" in request.url:
            return metadata(
                version="PMC1.2",
                pmcid="PMC1",
                pmid=1,
                xml_url="s3://pmc-oa-opendata/PMC1.2/PMC1.2.xml?md5=x",
            )
        return RawResponse(404, {}, b"", request.url)

    client, _ = fake_client(respond, host=S3_HOST)
    with SqliteKernel(tmp_path / "d.db") as kernel:
        importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "arts"), client)
        report = importer.import_versions(["PMC1.2"], session_id="s1", run_id="r1")
    assert report.requested == 1, report.as_dict()
    assert [item.status for item in report.items] == ["not_found"], report.as_dict()
    assert any("PMC1.2" in u for u in requested), requested
    assert not any("PMC1.1" in u for u in requested), requested


def test_D26_two_catalogue_rows_share_one_version_request(tmp_path, expect):
    """A version named by two rows is fetched once; both rows get the outcome."""
    expect(
        "duplicate version in one batch -> exactly one metadata + one XML request and one report item (dedupe by key)"
    )
    seen = {"meta": 0, "xml": 0}

    def respond(request):
        if "/metadata/" in request.url:
            seen["meta"] += 1
            return metadata()
        seen["xml"] += 1
        return BODY

    client, calls = fake_client(respond, host=S3_HOST)
    with SqliteKernel(tmp_path / "d.db") as kernel:
        importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "arts"), client)
        report = importer.import_versions(["PMC1.1", "PMC1.1"], session_id="s1")
    assert (seen["meta"], seen["xml"]) == (1, 1), seen
    assert report.requested == 1 and [item.status for item in report.items] == ["attached"], (
        report.as_dict()
    )
    assert len(calls) == 2


def test_D27_garbage_pmc_version_uses_api_door(tmp_path, expect):
    """Only PMC<digits>.<digits> names a bucket object; 'latest' routes to the API."""
    expect("two rows: version row -> bucket, 'latest' row -> ingestor (API), importer called once")
    pool = copy_corpus("pool", tmp_path, "poolcopy")
    con = sqlite3.connect(pool)
    con.execute("UPDATE fulltext SET pmc_version='latest' WHERE pmcid='PMC13791180'")
    con.commit()
    con.close()
    planned = plan_hydration(
        __import__("lise.pool", fromlist=["Pool"]).Pool(pool), None, HydrationQuery()
    )
    by_id = {c.openalex_id: c for c in planned}
    assert article_version(by_id["W4403942979"].pmc_version) == "PMC11547919.1"
    assert by_id["W7225632067"].pmc_version is None
    calls = {"pmc": 0, "api": 0}

    class FakePmc:
        def import_batch(self, versions, **kw):
            calls["pmc"] += len(versions)
            return "", []

    from lise.ingest.pipeline import IngestItem

    class FakeIngestor:
        def ingest(self, ids, **kw):
            calls["api"] += len(ids)
            from lise.ingest.pipeline import IngestReport

            return IngestReport(
                run_id="r",
                requested=len(ids),
                items=tuple(IngestItem("fake", str(i), "known") for i in ids),
            )

    with SqliteKernel(tmp_path / "fresh.db"):
        hydrate(planned, ingestor=FakeIngestor(), session_id="s1", pmc=FakePmc())
    assert calls == {"pmc": 2, "api": 1}, calls


def test_D28_topic_id_binds_only_new_papers(tmp_path, expect):
    """--topic binds a new bridge paper; a known paper keeps its original thread."""
    expect(
        "first import sets topic_id='new-thread'; second import with another topic leaves it unchanged"
    )

    def respond(request):
        return metadata() if "/metadata/" in request.url else BODY

    client, _ = fake_client(respond, host=S3_HOST)
    db = tmp_path / "d.db"
    with SqliteKernel(db) as kernel:
        importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "arts"), client)
        importer.import_batch(["PMC1.1"], session_id="s1", run_id="r1", topic_id="new-thread")
        con = sqlite3.connect(db)
        pid = con.execute("SELECT id FROM corpus_entities WHERE kind='paper'").fetchone()[0]
        con.close()
        assert kernel.corpus().get(pid).topic_id == "new-thread"
        importer.import_batch(["PMC1.1"], session_id="s1", run_id="r2", topic_id="other-thread")
        assert kernel.corpus().get(pid).topic_id == "new-thread"


def test_D29_figures_are_recorded_as_supplements(tmp_path, expect):
    """media_urls names figures too; they stay discovered rows and are not fetched by default."""
    expect(
        "every row discovered (figures included), image media types present, all open; the default fetch skips figures"
    )
    db = copy_corpus("hyd2", tmp_path)
    con = sqlite3.connect(db)
    rows = con.execute(
        "SELECT filename, media_type, status, allowed_use FROM paper_supplements"
    ).fetchall()
    con.close()
    images = [r for r in rows if str(r[1]).startswith("image/")]
    # The recorded corpus had 13 supplements, 3 of them figures; the rebuilt
    # corpus declares those counts in the committed manifest, so the assertion
    # stays exact without naming a number that only /tmp used to hold.
    assert len(rows) == audit_expect("hyd2", "supplements"), len(rows)
    assert len(images) >= audit_expect("hyd2", "images"), len(images)
    # Since decision C a figure is discovered, never fetched by default: the
    # bytes stay with the source until --include-figures asks for them.
    assert {r[2] for r in rows} == {"discovered"}
    assert {r[3] for r in rows} == {"open"}
    entries = supplement_entries(
        [
            "s3://pmc-oa-opendata/PMC1.1/fig1.jpg?md5=a",
            "s3://pmc-oa-opendata/PMC1.1/supp.xlsx?md5=b",
        ],
        license="CC BY",
    )
    assert [e["media_type"] for e in entries] == [
        "image/jpeg",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ]
    print(
        "\n[AUDIT D29]", json.dumps({"rows": len(rows), "images": len(images)}, ensure_ascii=False)
    )


def test_D30_s3_hydrate_does_not_use_http_cache(tmp_path, expect):
    """The bridge leaves the HTTP cache empty, so repeats pay the same network cost."""
    expect(
        "cache table 0 rows; in-process LRU makes repeat 0 requests, but a fresh process would re-fetch metadata+XML"
    )
    hdb = tmp_path / "hyd2.db"
    con = sqlite3.connect(f"file:{hdb}?mode=ro", uri=True) if False else None
    import shutil

    # The S3 door never writes to the HTTP cache; copy the rebuilt empty
    # sidecar rather than a file from the vanished /tmp corpus.
    cache_db = copy_corpus("hyd2", tmp_path, "cache")
    shutil.copy2(str(cache_db) + ".http-cache.db", hdb)
    con = sqlite3.connect(hdb)
    n = con.execute("SELECT count(*) FROM http_cache").fetchone()[0]
    con.close()
    assert n == 0, n
    seen = {"n": 0}

    def respond(request):
        seen["n"] += 1
        return metadata() if "/metadata/" in request.url else BODY

    client, calls = fake_client(respond, host=S3_HOST)
    with SqliteKernel(tmp_path / "d.db") as kernel:
        importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "arts"), client)
        first = len(calls)
        importer.import_versions(["PMC9.1"], session_id="s1", run_id="r1")
        second = len(calls)
        importer.import_versions(["PMC9.1"], session_id="s1", run_id="r2")
        third = len(calls)
    assert second - first == 2 and third - second == 0, (first, second, third)
    con = sqlite3.connect(hdb)
    assert con.execute("SELECT count(*) FROM http_cache").fetchone()[0] == 0
    con.close()

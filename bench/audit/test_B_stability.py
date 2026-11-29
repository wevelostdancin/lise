"""B — stability and reproducibility on the real corpora."""

from __future__ import annotations

import gzip
import json
import os
import re
import sqlite3
import unicodedata
from pathlib import Path

import pytest
from conftest import (
    copy_corpus,
    fake_client,
    file_store,
    golden,
    run_cli,
)

from lise.artifacts import FileArtifactStore, check_quote, normalize_text
from lise.ingest.bookmark import KIND_HYDRATION, BookmarkQueue, bookmark_path
from lise.ingest.cache import HttpCache
from lise.ingest.errors import SourceError
from lise.ingest.http import HostPolicy, HttpClient, RawResponse
from lise.ingest.jats import MAX_JATS_BYTES, parse_jats
from lise.ingest.pipeline import Ingestor, IngestPolicy
from lise.ingest.records import SourceId
from lise.ingest.sources.europepmc import EuropePmcSource
from lise.kernel import SqliteKernel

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
CACHE = Path("/Users/vitalypesnev/Projects/lise/bench/golden/real/cache")


def _digests(db: Path) -> dict[str, str]:
    con = sqlite3.connect(db)
    rows = con.execute(
        "SELECT e.id, e.payload FROM corpus_entities e WHERE e.kind='paper'"
    ).fetchall()
    con.close()
    out = {}
    for pid, payload in rows:
        data = json.loads(payload)
        if data.get("artifact_sha256"):
            out[pid] = data["artifact_sha256"]
    return out


class _NoNetwork:
    def __init__(self):
        self.calls = 0

    def __call__(self, request):
        self.calls += 1
        raise AssertionError(f"network used: {request.url}")


def test_B11_offline_reingest_from_cache_reproduces_digests(tmp_path, expect):
    """Fresh corpus + copied HTTP cache + no network reproduces all 8 artifact digests."""
    expect("8/8 papers attached with the same artifact_sha256 as real.db; transport calls == 0")
    reference = copy_corpus("real", tmp_path, "reference")
    known = _digests(reference)
    cache_copy = Path(str(reference) + ".http-cache.db")
    fresh = tmp_path / "offline.db"
    block = _NoNetwork()
    client = HttpClient(
        policies=[HostPolicy("www.ebi.ac.uk", min_interval=0.0, retries=0)],
        transport=block,
        clock=lambda: 0.0,
        sleep=lambda _: None,
    )
    with SqliteKernel(fresh) as kernel:
        ingestor = Ingestor(
            kernel, FileArtifactStore(tmp_path / "arts"), client=client, cache=HttpCache(cache_copy)
        )
        report = ingestor.ingest(
            [f"pmcid:{p}" for p in PMCIDS],
            session_id="offline",
            source="europepmc",
            policy=IngestPolicy(retraction_check=False),
        )
    got = _digests(fresh)
    assert len(got) == 8, (len(got), report.as_dict())
    assert set(got.values()) == set(known.values()), (sorted(got.values()), sorted(known.values()))
    assert block.calls == 0, block.calls


def test_B12_second_hydration_makes_zero_requests(tmp_path, expect):
    """Resume of a completed run asks nothing and changes no artifact/supplement row."""
    expect("resume: 0 ingestor/importer calls, artifact digests and 13 supplements unchanged")
    db = copy_corpus("hyd2", tmp_path)
    from lise.ingest.hydrate import resume_hydration

    before = _digests(db)
    con = sqlite3.connect(db)
    supplements = con.execute("SELECT count(*) FROM paper_supplements").fetchone()[0]
    con.close()

    class Boom:
        def ingest(self, *a, **k):
            raise AssertionError("ingestor called on completed run")

    class BoomPmc:
        def import_batch(self, *a, **k):
            raise AssertionError("PMC importer called on completed run")

    queue = BookmarkQueue(bookmark_path(db))
    with SqliteKernel(db) as kernel:
        report = resume_hydration(
            queue,
            "43de5195bfbd4fd48c46e26a1df71d46",
            ingestor=Boom(),
            corpus=kernel.corpus(),
            artifacts=file_store(db),
            pmc=BoomPmc(),
        )
    queue.close()
    assert report.counts().get("attached", 0) + report.counts().get("known", 0) == 3, (
        report.as_dict()
    )
    assert _digests(db) == before
    con = sqlite3.connect(db)
    assert con.execute("SELECT count(*) FROM paper_supplements").fetchone()[0] == supplements
    con.close()


def test_B13_s3_and_efetch_texts_match_for_three_real_articles(tmp_path, expect):
    """Bucket route and API route produced the same canonical text and digest for 3 real papers."""
    expect(
        "3/3 overlapping papers: identical artifact_sha256 and identical text across real.db and hyd2.db"
    )
    api = copy_corpus("real", tmp_path, "api")
    s3 = copy_corpus("hyd2", tmp_path, "s3")

    def by_pmcid(db):
        con = sqlite3.connect(db)
        rows = con.execute(
            "SELECT p.value, e.payload FROM paper_identifiers p JOIN corpus_entities e"
            " ON e.id=p.paper_id WHERE p.scheme='pmcid' AND e.kind='paper'"
        ).fetchall()
        con.close()
        return {pmcid: json.loads(payload) for pmcid, payload in rows}

    api_rows, s3_rows = by_pmcid(api), by_pmcid(s3)
    common = sorted(set(api_rows) & set(s3_rows))
    assert len(common) == 3, common
    for pmcid in common:
        a, b = api_rows[pmcid], s3_rows[pmcid]
        assert a["artifact_sha256"] == b["artifact_sha256"], (
            pmcid,
            a["artifact_sha256"],
            b["artifact_sha256"],
        )
        ta = file_store(api).get(a["artifact_sha256"])
        tb = file_store(s3).get(b["artifact_sha256"])
        assert normalize_text(ta) == normalize_text(tb), pmcid


def test_B14_jats_excluded_sections_are_route_independent(tmp_path, expect):
    """Service sections are dropped on both routes; back matter goes whole.

    The decided rule (CONTRACT, JATS normalisation) is that back matter is
    excluded entirely, so text does not depend on whether a publisher put a
    section in `<body>` or in `<back>`. The price is that a data-availability
    statement stored in `<back>` is not evidence today; it is an open product
    gap, not a route dependence.
    """
    expect(
        "ack/keyword/contrib excluded on both routes; back matter dropped whole, so data-availability is not in the text"
    )
    head = (
        b"<article><front><article-meta><title-group><article-title>T</article-title>"
        b"</title-group><pub-date><year>2024</year></pub-date></article-meta></front>"
    )
    result = b'<sec sec-type="results"><p>Result text.</p></sec>'
    services = (
        b'<sec sec-type="acknowledgements"><p>Ack text.</p></sec>'
        b'<sec sec-type="kwd-group"><p>Keyword text.</p></sec>'
        b'<sec sec-type="contrib-info"><p>Contrib text.</p></sec>'
    )
    tail = b"<back><sec><title>Data availability</title><p>Data are available at X.</p></sec></back></article>"
    body_route = head + b"<body>" + result + services + b"</body>" + tail
    back_route = (
        head
        + b"<body>"
        + result
        + b"</body>"
        + b"<back>"
        + services
        + b"<sec><title>Data availability</title><p>Data are available at X.</p></sec></back></article>"
    )
    a = parse_jats(body_route).text
    b = parse_jats(back_route).text
    assert a == b, (a[:300], b[:300])
    assert "Result text." in a
    for forbidden in (
        "Ack text.",
        "Keyword text.",
        "Contrib text.",
        "Data are available at X.",
    ):
        assert forbidden not in a, forbidden


def test_B15_malformed_xml_bom_crlf_and_dtd(tmp_path, expect):
    """Only well-formed UTF-8 JATS without entity declarations is parsed.

    A bare external DOCTYPE is allowed on purpose: real PMC articles arrive as
    `<!DOCTYPE article PUBLIC ... "https://jats.nlm.nih.gov/...dtd">`, and
    contract rule 17 refuses entity declarations and an internal subset, not an
    external identifier; expat never resolves it. Refusing every DOCTYPE would
    make the parser reject the corpus it is built for.
    """
    expect(
        "truncation/entity/internal DTD/non-UTF8 declaration -> SourceError; external SYSTEM DOCTYPE tolerated; BOM+CRLF clean"
    )
    valid = b'<article><body><sec sec-type="results"><p>Hello</p></sec></body></article>'
    bads = [
        b"<article><body><p>unclosed",
        valid + b"<",
        b'<!DOCTYPE article [<!ENTITY x "boom">]>' + valid,
        b'<?xml version="1.0" encoding="latin-1"?>' + valid,
        b"\xff\xfe\x00bad",
    ]
    for raw in bads:
        with pytest.raises(SourceError):
            parse_jats(raw)
    assert "Hello" in parse_jats(b'<!DOCTYPE article SYSTEM "http://evil/x.dtd">' + valid).text
    parsed = parse_jats(b"\xef\xbb\xbf" + valid.replace(b"Hello", b"A\r\nB"))
    # A line break inside a paragraph is whitespace: canonical text collapses the
    # run to one space, so the same sentence is citable however it was wrapped.
    assert parsed.text == "A B"


def test_B16_jats_above_8mib_is_refused(tmp_path, expect):
    """A 9 MiB JATS body is rejected by the size limit before parsing."""
    expect("SourceError with size message; no partially parsed text")
    huge = b"<article><body><p>" + b"x" * (9 * 1024 * 1024) + b"</p></body></article>"
    assert len(huge) > MAX_JATS_BYTES
    with pytest.raises(SourceError, match="larger than"):
        parse_jats(huge)


def test_B17_unicode_quotes_normalize_without_breaking_offsets(tmp_path, expect):
    """Real golden quotes with thin/NBSP spaces verify at normalized offsets."""
    expect(
        "golden quotes verify at normalized JATS offsets; normalize_text is NFC+newlines only, NFKC not applied"
    )
    db = copy_corpus("real", tmp_path)
    store = file_store(db)
    cases = golden()["cases"]
    matched = 0
    thin = 0
    for case in cases:
        pmcid = case["name"].upper()
        con = sqlite3.connect(db)
        row = con.execute(
            "SELECT e.payload FROM corpus_entities e JOIN paper_identifiers p ON p.paper_id=e.id"
            " WHERE p.scheme='pmcid' AND p.value=?",
            (pmcid,),
        ).fetchone()
        con.close()
        if row is None:
            continue
        payload = json.loads(row[0])
        if not payload.get("artifact_sha256"):
            continue
        text = normalize_text(store.get(payload["artifact_sha256"]))
        for item in case["claims"]:
            quote = item["quote"]
            normalized = re.sub(r"[ \t\r\n\u00a0\u2009\u202f]+", " ", quote).strip()
            if any(ch in quote for ch in "\u00a0\u2009\u202f"):
                thin += 1
            start = text.find(normalized)
            if start < 0:
                continue
            matched += 1
            assert check_quote(text, (start, start + len(normalized)), normalized) is None
    # Since 2026-11-28 the golden quotes are canonical: a thin space in the
    # article is a plain space in the quote, so the set carries none of these
    # characters. The property under test is that each quote still lands at an
    # offset that verifies against the artifact.
    assert matched >= 30, matched
    assert thin == 0, thin
    raw = "A\u00a0B\u2009C\u2014D"
    assert normalize_text(raw) == raw  # normalize_text only composes; JATS collapses spaces
    assert unicodedata.normalize("NFKC", raw) != normalize_text(raw)


def test_B18_source_errors_are_per_item_and_run_continues(tmp_path, expect):
    """404/500/empty/HTML responses become terminal per-item outcomes; the run keeps going."""
    expect(
        "404 -> not_found; empty body, 500 and HTML -> per-item error; a valid record still yields ok"
    )
    host = "www.ebi.ac.uk"

    def respond(request):
        url = request.url
        if "good" in url:
            body = {
                "resultList": {
                    "result": [
                        {
                            "title": "T",
                            "authorString": "A B",
                            "journalTitle": "J",
                            "pubYear": "2024",
                            "doi": "10.1000/good",
                            "id": "OK1",
                            "source": "MED",
                        }
                    ]
                }
            }
            return RawResponse(200, {}, json.dumps(body).encode(), url)
        if "absent" in url:
            return RawResponse(404, {}, b"", url)
        if "fails" in url:
            return RawResponse(500, {}, b"", url)
        if "htmlpage" in url:
            return RawResponse(200, {}, b"<html>not json</html>", url)
        return RawResponse(200, {}, b"", url)

    client, calls = fake_client(respond, host=host, retries=0)
    adapter = EuropePmcSource(client)
    statuses = {}
    for key in (
        "10.1000/good",
        "10.1000/absent",
        "10.1000/fails",
        "10.1000/htmlpage",
        "10.1000/blank",
    ):
        outcome = adapter.fetch([SourceId("doi", key)])[0]
        statuses[key] = outcome.status
    assert statuses["10.1000/good"] == "ok", statuses
    assert statuses["10.1000/absent"] == "not_found", statuses
    assert statuses["10.1000/blank"] == "error", statuses
    assert statuses["10.1000/fails"] == "error", statuses
    assert statuses["10.1000/htmlpage"] == "error", statuses
    assert len(calls) == 5


def test_B19_hydration_bookmark_versions(tmp_path, expect):
    """Future/garbage schema refused; a v2/v3 bookmark migrates to v4 intact."""
    expect(
        "99 and 'latest' -> ValueError; v2/v3 -> opens as v4 with rows, payload and options preserved"
    )
    import shutil

    src = Path(str(copy_corpus("hyd2", tmp_path, "h2")) + ".bookmark.db")
    for value in ("99", "latest"):
        path = tmp_path / f"q{value}.db"
        shutil.copy2(src, path)
        con = sqlite3.connect(path)
        con.execute("UPDATE meta SET value=? WHERE key='schema_version'", (value,))
        con.commit()
        con.close()
        with pytest.raises(ValueError):
            BookmarkQueue(path)
    # The pre-4 hydration sidecar is keyed by OpenAlex id and has no payload
    # column; its catalogue row and licence policy must survive the rewrite.
    path = tmp_path / "v3.db"
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
        "CREATE TABLE runs (run_id TEXT PRIMARY KEY, created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL, session_id TEXT NOT NULL, topic_id TEXT, options TEXT);"
        "CREATE TABLE items (run_id TEXT NOT NULL, openalex_id TEXT NOT NULL,"
        " identifier TEXT NOT NULL DEFAULT '', identifiers TEXT NOT NULL DEFAULT '{}',"
        " title TEXT NOT NULL DEFAULT '', year INTEGER NOT NULL DEFAULT 0, quartile TEXT,"
        " pmc_version TEXT, status TEXT NOT NULL, paper_id TEXT,"
        " attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',"
        " corpus_run_id TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,"
        " PRIMARY KEY (run_id, openalex_id));"
    )
    con.execute("INSERT INTO meta(key, value) VALUES ('schema_version', '3')")
    con.execute(
        "INSERT INTO runs(run_id, created_at, updated_at, session_id, topic_id, options)"
        " VALUES ('r1','now','now','s1',NULL,?)",
        ('{"full_text": true, "allow_unknown_license": false}',),
    )
    con.execute(
        "INSERT INTO items(run_id, openalex_id, identifier, status, updated_at)"
        " VALUES ('r1','W1','pmcid:PMC1','attached','now')"
    )
    con.commit()
    con.close()
    queue = BookmarkQueue(path)
    con = sqlite3.connect(path)
    assert con.execute("SELECT count(*) FROM items").fetchone()[0] == 1
    assert con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "4"
    cols = [r[1] for r in con.execute("PRAGMA table_info(items)")]
    assert "work_key" in cols and "payload" in cols and "openalex_id" not in cols
    assert "kind" in [r[1] for r in con.execute("PRAGMA table_info(runs)")]
    con.close()
    header = queue.get_run("r1")
    assert header["kind"] == KIND_HYDRATION
    assert header["options"] == {"full_text": True, "allow_unknown_license": False}
    item = queue.items("r1")[0]
    assert item.work_key == "W1" and item.status == "attached"
    assert item.payload["identifier"] == "pmcid:PMC1"
    queue.close()


def test_B21_closed_hypothesis_keeps_its_status_when_the_artifact_drifts(tmp_path, expect):
    """The status is historical; the live verdict fails without rewriting it."""
    expect("status stays supported; show and investigate report live=failed on a drifted artifact")
    db = copy_corpus("real2", tmp_path, label="drift")
    from lise.service import update_hypothesis

    with SqliteKernel(db) as kernel:
        corpus = kernel.corpus()
        hypothesis = next(iter(corpus.page(kind="hypothesis", limit=10)))
        update_hypothesis(kernel, hypothesis.id, status="supported", session_id="audit")
        support = next(link for link in corpus.links_of(hypothesis.id) if link.rel == "supports")
        claim = corpus.get(support.dst_id)
        assert claim is not None
        paper = corpus.get(str(claim.payload["paper_id"]))
        assert paper is not None
        sha = str(paper.payload["artifact_sha256"])

    artifacts = Path(str(db) + ".artifacts")
    path = artifacts / sha[:2] / f"{sha}.txt.gz"
    text = gzip.decompress(path.read_bytes()).decode("utf-8")
    path.write_bytes(gzip.compress(("X" + text[1:]).encode("utf-8")))

    shown = run_cli(["show", "--db", db, hypothesis.id, "--artifacts", artifacts])
    assert shown.returncode == 0, shown.stderr[-400:]
    payload = json.loads(shown.stdout)
    assert payload["payload"]["status"] == "supported"
    assert payload["evidence_status"]["live"] == "failed"
    assert payload["evidence_status"]["artifacts_checked"] is True

    report = run_cli(
        [
            "investigate",
            "--db",
            db,
            "--hypothesis",
            hypothesis.id,
            "--artifacts",
            artifacts,
            "--json",
        ]
    )
    assert report.returncode == 1, report.stderr[-400:]
    body = json.loads(report.stdout)
    assert body["status"] == "supported"
    assert body["evidence_status"]["live"] == "failed"


def test_B20_extract_claims_without_model_or_cache_fails_cleanly(tmp_path, expect):
    """No model -> explicit error; --offline without a cache -> refusal; corpus untouched."""
    expect("both invocations return code 1 with 'model is required' / 'not cached'; 0 new claims")
    db = copy_corpus("hyd2", tmp_path)
    con = sqlite3.connect(db)
    pid = con.execute("SELECT id FROM corpus_entities WHERE kind='paper' LIMIT 1").fetchone()[0]
    before = con.execute("SELECT count(*) FROM corpus_entities").fetchone()[0]
    con.close()
    env = {k: v for k, v in os.environ.items() if not k.startswith("LISE_LLM")}
    r1 = run_cli(
        ["extract-claims", "--db", db, "--paper", pid, "--session", "s", "--offline"], env=env
    )
    assert r1.returncode == 1 and "model is required" in r1.stderr, (r1.returncode, r1.stderr[:300])
    r2 = run_cli(
        [
            "extract-claims",
            "--db",
            db,
            "--paper",
            pid,
            "--session",
            "s",
            "--model",
            "test-model",
            "--offline",
            "--cache",
            tmp_path / "missing-llm.db",
        ],
        env=env,
    )
    assert r2.returncode == 1 and "not cached" in r2.stderr, (r2.returncode, r2.stderr[:300])
    con = sqlite3.connect(db)
    assert con.execute("SELECT count(*) FROM corpus_entities").fetchone()[0] == before
    con.close()

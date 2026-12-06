"""Offline builders for the adversarial audit corpora.

The audit suite historically read three SQLite databases from /tmp/lise-real.
They are rebuilt here from the same committed bytes as pass 0: the eight CC BY
PMC JATS articles in golden_8/texts, their metadata in papers.json and the tiny
JATS fixture in tests/fixtures. Every write goes through a product code path --
parse_jats + attach_paper, PmcOaImporter, HttpCache, BookmarkQueue, init_pool /
import_works / import_fulltext -- and every HTTP response is served by an
in-memory transport. No builder opens a socket or reads the wall clock.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lise.artifacts import FileArtifactStore, normalize_text
from lise.ingest.bookmark import KIND_HYDRATION, BookmarkQueue
from lise.ingest.cache import HttpCache
from lise.ingest.http import HostPolicy, HttpClient, RawResponse
from lise.ingest.jats import parse_jats
from lise.ingest.pmc_s3 import PmcOaImporter
from lise.ingest.records import SourceRecord
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper, citation_token
from lise.pool import init_pool
from lise.pool_build import import_fulltext, import_works
from lise.service import add_evidence, attach_claim, attach_paper, create_hypothesis

ROOT = Path(__file__).resolve().parents[2]
GOLDEN8 = Path(__file__).resolve().parent / "golden_8"
S3_HOST = "pmc-oa-opendata.s3.amazonaws.com"
#: Fixed provenance instant: no builder reads the wall clock. Ten-year TTLs
#: keep the cached responses fresh on every machine without a moving expiry.
NOW = datetime(2026, 1, 2, tzinfo=UTC)
TTL = 10 * 365 * 24 * 3600
#: The completed hydration the offline-resume case replays.
HYD_RUN = "43de5195bfbd4fd48c46e26a1df71d46"
#: Deterministic catalogue ids: the two ids the S3-route cases name are kept
#: from the recorded corpus, the third is a stable stand-in for its work.
WORK_IDS = {
    "PMC11547919": "W4403942979",
    "PMC13656753": "W7225632068",
    "PMC13791180": "W7225632067",
}


class AuditCorpusError(RuntimeError):
    """A committed input does not match the manifest, or a build is incomplete."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _texts(spec: dict[str, Any], manifest: dict[str, Any], target: Path) -> dict[str, bytes]:
    """Verify and unpack the committed JATS bytes into the corpus cache."""
    source = manifest["corpora"][spec["source_corpus"]]
    cache = target / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    raws: dict[str, bytes] = {}
    for item in source["texts"]:
        packed = (GOLDEN8 / item["text_file"]).read_bytes()
        if _sha(packed) != item["gzip_sha256"]:
            raise AuditCorpusError(f"{item['text_file']}: gzip digest differs from the manifest")
        raw = gzip.decompress(packed)
        if _sha(raw) != item["raw_sha256"] or len(raw) != item["raw_bytes"]:
            raise AuditCorpusError(f"{item['text_file']}: raw digest differs from the manifest")
        (cache / f"{item['case']}.full.xml").write_bytes(raw)
        raws[item["pmcid"]] = raw
    return raws


def _papers() -> dict[str, dict[str, Any]]:
    # The richer of the two committed paper tables: it carries pmid, doi, dates
    # and text lengths that the reduced golden_8 copy omits.
    source = ROOT / "bench/golden/real/papers.json"
    payload = json.loads(source.read_text(encoding="utf-8"))
    return {item["pmcid"]: item for item in payload["papers"]}


def _clean(db: Path) -> None:
    for leftover in (db, Path(f"{db}-wal"), Path(f"{db}-shm"), Path(f"{db}-journal")):
        leftover.unlink(missing_ok=True)
    shutil.rmtree(Path(f"{db}.artifacts"), ignore_errors=True)
    for sidecar in (".http-cache.db", ".bookmark.db"):
        Path(f"{db}{sidecar}").unlink(missing_ok=True)


def _count(db: Path, table: str, *, where: str = "") -> int:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return int(con.execute(f"SELECT count(*) FROM {table} {where}").fetchone()[0])
    except sqlite3.DatabaseError as exc:
        raise AuditCorpusError(f"{db}: {exc}") from exc
    finally:
        con.close()


def build_real(spec: dict[str, Any], target: Path, raws: dict[str, bytes]) -> dict[str, Any]:
    """Rebuild real2.db, its artifacts and the offline HTTP cache."""
    db = target / spec["build"]["db_name"]
    _clean(db)
    manifest = _papers()
    artifacts = FileArtifactStore(Path(f"{db}.artifacts"))
    with SqliteKernel(db) as kernel:
        pid = ""
        for pmcid, raw in raws.items():
            item = manifest[pmcid]
            text = parse_jats(raw).text
            if _sha(text.encode("utf-8")) != item["artifact_sha256"]:
                raise AuditCorpusError(f"{pmcid}: parsed text digest differs from papers.json")
            published = str(item.get("published_at") or "")
            paper = Paper(
                title=str(item["title"]),
                authors=("Unknown",),
                year=int(published[:4]) if published[:4].isdigit() else 2024,
                pmid=item.get("pmid"),
                pmcid=pmcid,
                doi=item.get("doi"),
                source="europepmc",
                published_at=published,
                license=str(item.get("license") or ""),
                allowed_use=str(item.get("allowed_use") or "unknown"),
                is_retracted=bool(item.get("is_retracted")),
                retraction_checked_at=item.get("retraction_checked_at"),
            )
            pid = attach_paper(
                kernel,
                paper,
                session_id="audit-rebuild",
                artifact_store=artifacts,
                artifact_text=text,
            )
        # The drift case needs one closed hypothesis supported by a claim whose
        # quote comes from a real artifact, so build it through the same
        # service calls a user would make rather than hand-writing SQL rows.
        sha = str(kernel.corpus().get(pid).payload["artifact_sha256"])
        text = normalize_text(artifacts.get(sha))
        start = min(max(text.find("Methods") + 100, 0), len(text) - 120)
        quote = text[start : start + 100]
        start = text.find(quote)
        claim = Claim(
            text="audit claim",
            paper_id=pid,
            locator="sec:audit/p:1",
            quote=quote,
            quote_offsets=(start, start + len(quote)),
            citation_token=citation_token(pid, (start, start + len(quote)), quote),
        )
        hid = create_hypothesis(kernel, "audit hypothesis", session_id="audit-rebuild")
        cid = attach_claim(kernel, claim, session_id="audit-rebuild", artifact_store=artifacts)
        add_evidence(kernel, hid, cid, justification="audit", session_id="audit-rebuild")

    # Cache the metadata and the JATS body of all eight articles so a fresh
    # ingest with a blocked transport reproduces the same artifact digests.
    cache = HttpCache(Path(f"{db}.http-cache.db"))
    entries = []
    for pmcid, raw in raws.items():
        item = manifest[pmcid]
        record = SourceRecord(
            source="europepmc",
            source_id=pmcid,
            title=str(item["title"]),
            authors=("Unknown",),
            year=int(str(item.get("published_at"))[:4]),
            pmid=item.get("pmid"),
            pmcid=pmcid,
            doi=item.get("doi"),
            published_at=str(item.get("published_at") or ""),
            license="CC BY",
            is_open_access=True,
            full_text_url=f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML",
            full_text_kind="jats",
            source_url="https://www.ebi.ac.uk/europepmc/webservices/rest/search",
            raw_sha256=_sha(raw),
            retrieved_at=NOW.isoformat(),
        )
        entries.append(
            cache.build_entry(
                source="europepmc",
                item_key=f"pmcid:{pmcid}",
                status="ok",
                body=record.to_json().encode("utf-8"),
                url=record.source_url,
                content_type="application/vnd.lise.record+json",
                ttl_seconds=TTL,
                now=NOW,
            )
        )
        entries.append(
            cache.build_entry(
                source="europepmc:fulltext",
                item_key=pmcid,
                status="ok",
                body=raw,
                url=(
                    "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
                    f"?db=pmc&id={pmcid}&rettype=xml"
                ),
                content_type="application/xml",
                ttl_seconds=TTL,
                now=NOW,
            )
        )
    cache.put_many(entries)
    cache.close()
    return {
        "db": str(db),
        "papers": _count(db, "corpus_entities", where="WHERE kind='paper'"),
        "claims": _count(db, "corpus_entities", where="WHERE kind='claim'"),
        "cache_entries": len(entries),
    }


def build_hyd(spec: dict[str, Any], target: Path, raws: dict[str, bytes]) -> dict[str, Any]:
    """Rebuild hyd2.db through the S3 importer, with synthesised envelopes."""
    db = target / spec["build"]["db_name"]
    _clean(db)
    manifest = _papers()
    media = dict(spec["media_urls"])
    versions = list(spec["versions"])

    def transport(request: Any) -> RawResponse:
        url = request.url
        if "/metadata/" in url:
            version = url.rsplit("/", 1)[-1].removesuffix(".json")
            pmcid = version.split(".")[0]
            meta = {
                "pmcid": pmcid,
                "version": int(version.rsplit(".", 1)[1]),
                "pmid": str(manifest[pmcid]["pmid"]),
                "doi": manifest[pmcid]["doi"],
                "title": manifest[pmcid]["title"],
                "citation": "Journal. 2024 Mar;1(1):1-2.",
                "is_pmc_openaccess": True,
                "is_manuscript": False,
                "is_retracted": False,
                "license_code": "CC BY",
                "xml_url": f"s3://pmc-oa-opendata/{version}/{version}.xml?md5=abc",
                "media_urls": media[pmcid],
            }
            return RawResponse(200, {}, json.dumps(meta).encode("utf-8"), url)
        version = url.rsplit("/", 2)[-2]
        pmcid = version.split(".")[0]
        if pmcid not in raws:
            return RawResponse(404, {}, b"", url)
        return RawResponse(200, {}, raws[pmcid], url)

    client = HttpClient(
        policies=[HostPolicy(S3_HOST, min_interval=0.0, retries=0)],
        transport=transport,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now=lambda: NOW,
    )
    with SqliteKernel(db) as kernel:
        report = PmcOaImporter(
            kernel, FileArtifactStore(Path(f"{db}.artifacts")), client
        ).import_versions(versions, session_id="audit-rebuild", run_id="hyd2-rebuild")
    if report.attached != len(versions):
        raise AuditCorpusError(f"hyd2: {report.attached} papers attached, expected {len(versions)}")

    # The S3 door has no HTTP cache by design; keep an empty one as the fixture
    # the no-cache case copies before checking that a repeat would re-fetch.
    HttpCache(Path(f"{db}.http-cache.db")).close()

    con = sqlite3.connect(db)
    rows = con.execute(
        "SELECT p.value, e.id FROM paper_identifiers p JOIN corpus_entities e"
        " ON e.id=p.paper_id WHERE p.scheme='pmcid' AND e.kind='paper'"
    ).fetchall()
    con.close()
    paper_ids = dict(rows)
    planned = []
    for version in versions:
        pmcid = version.split(".")[0]
        planned.append(
            (
                WORK_IDS[pmcid],
                {
                    "identifier": f"pmcid:{pmcid}",
                    "identifiers": {"pmcid": pmcid},
                    "title": manifest[pmcid]["title"],
                    "year": int(str(manifest[pmcid]["published_at"])[:4]),
                    "quartile": "Q1",
                    "pmc_version": version,
                    "paper_id": None,
                },
                "pending",
            )
        )
    bookmark = BookmarkQueue(Path(f"{db}.bookmark.db"))
    bookmark.create_run(
        HYD_RUN,
        kind=KIND_HYDRATION,
        session_id="audit-rebuild",
        options={"full_text": True, "allow_unknown_license": False, "allow_non_commercial": False},
        planned=planned,
    )
    bookmark.record_many(
        HYD_RUN,
        [
            (
                WORK_IDS[version.split(".")[0]],
                "attached",
                paper_ids[version.split(".")[0]],
                "",
                "hyd2-rebuild",
            )
            for version in versions
        ],
    )
    bookmark.close()
    supplements = _count(db, "paper_supplements")
    if supplements != spec["expect"]["supplements"]:
        raise AuditCorpusError(
            f"hyd2: {supplements} supplements, expected {spec['expect']['supplements']}"
        )
    images = _count(db, "paper_supplements", where="WHERE media_type LIKE 'image/%'")
    if images < spec["expect"]["images"]:
        raise AuditCorpusError(
            f"hyd2: {images} figures, expected at least {spec['expect']['images']}"
        )
    return {
        "db": str(db),
        "papers": _count(db, "corpus_entities", where="WHERE kind='paper'"),
        "supplements": supplements,
        "images": images,
        "bookmark_items": len(planned),
        "cache_entries": 0,
    }


def build_pool(spec: dict[str, Any], target: Path, raws: dict[str, bytes]) -> dict[str, Any]:
    """Rebuild the small OpenAlex catalogue the bridge cases query."""
    db = target / spec["build"]["db_name"]
    _clean(db)
    manifest = _papers()
    init_pool(db)
    works = []
    mirror = []
    for pmcid, openalex_id in WORK_IDS.items():
        item = manifest[pmcid]
        works.append(
            {
                "openalex_id": openalex_id,
                "doi": item["doi"],
                "pmid": item["pmid"],
                "pmcid": pmcid,
                "title": item["title"],
                "year": int(str(item["published_at"])[:4]),
                "journal": "Journal",
                "work_type": "article",
                "domain": "Health Sciences",
                "field": "Medicine",
                "topic": "Audit topic",
                "topic_id": "T1",
                "is_oa": True,
                "license": "cc by",
                "updated_at": "2026-01-02T00:00:00",
            }
        )
        mirror.append(
            {
                "pmcid": pmcid,
                "sha256": item["artifact_sha256"],
                "chars": item["text_chars"],
                "source": "pmc-oa",
                "pmc_version": f"{pmcid}.1",
            }
        )
    import_works(db, works)
    import_fulltext(db, mirror)
    return {
        "db": str(db),
        "works": _count(db, "works"),
        "fulltext": _count(db, "fulltext"),
    }


BUILDERS = {
    "real": build_real,
    "hyd": build_hyd,
    "pool": build_pool,
}


def build(
    corpus_id: str, spec: dict[str, Any], target: Path, manifest: dict[str, Any]
) -> dict[str, Any]:
    """Materialise one audit corpus and return its digestable details."""
    raws = _texts(spec, manifest, target)
    variant = spec["build"]["variant"]
    details = BUILDERS[variant](spec, target, raws)
    details["variant"] = variant
    return details


def cache_is_valid(spec: dict[str, Any], target: Path) -> bool:
    """Cheap warm-cache check; the gate path rebuilds and verifies anyway."""
    db = target / spec["build"]["db_name"]
    if not db.is_file():
        return False
    variant = spec["build"]["variant"]
    expected = spec["expect"]
    try:
        if variant == "real":
            return (
                Path(f"{db}.artifacts").is_dir()
                and Path(f"{db}.http-cache.db").is_file()
                and _count(db, "corpus_entities", where="WHERE kind='paper'") == expected["papers"]
                and _count(db, "corpus_entities", where="WHERE kind='claim'") == expected["claims"]
            )
        if variant == "hyd":
            return (
                Path(f"{db}.artifacts").is_dir()
                and Path(f"{db}.bookmark.db").is_file()
                and Path(f"{db}.http-cache.db").is_file()
                and len(list((target / "cache").glob("*.full.xml"))) == 8
                and _count(db, "corpus_entities", where="WHERE kind='paper'") == expected["papers"]
                and _count(db, "paper_supplements") == expected["supplements"]
            )
        if variant == "pool":
            return (
                _count(db, "works") == expected["works"]
                and _count(db, "fulltext") == expected["fulltext"]
            )
    except AuditCorpusError:
        return False
    return False

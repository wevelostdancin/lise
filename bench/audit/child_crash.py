"""Child process for A01: crash mid-import with a fake S3 transport."""

import os
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import file_store, metadata

from lise.ingest.bookmark import KIND_PMC, BookmarkQueue, bookmark_path
from lise.ingest.http import HostPolicy, HttpClient, RawResponse
from lise.ingest.pmc_s3 import PmcOaImporter
from lise.kernel import SqliteKernel

db = Path(sys.argv[1])
xmls = {Path(p).name: Path(p).read_bytes() for p in sys.argv[2:4]}
mode = sys.argv[4]
versions = ["PMC13661952.1", "PMC13716009.1"]
xml_calls = 0


def transport(request):
    global xml_calls
    url = request.url
    if "/metadata/" in url:
        version = url.rsplit("/", 1)[-1].removesuffix(".json")
        pmcid = version.split(".")[0]
        return RawResponse(
            200,
            {},
            metadata(
                version=version, pmcid=pmcid, pmid=int(pmcid[3:]), doi=f"10.1000/{pmcid.lower()}"
            ),
            url,
        )
    xml_calls += 1
    if mode == "kill" and xml_calls == 2:
        time.sleep(0.15)
        os.kill(os.getpid(), signal.SIGKILL)
    name = f"pmc{versions[xml_calls - 1].split('.')[0][3:]}.full.xml"
    return RawResponse(200, {}, xmls[name], url)


client = HttpClient(
    policies=[HostPolicy("pmc-oa-opendata.s3.amazonaws.com", min_interval=0.0, retries=0)],
    transport=transport,
    clock=lambda: 0.0,
    sleep=lambda _: None,
)
with SqliteKernel(db) as kernel:
    q = BookmarkQueue(bookmark_path(db))
    q.create_run("crash-run", kind=KIND_PMC, session_id="s1", source={"kind": "manual"})
    PmcOaImporter(kernel, file_store(db), client).import_versions(
        versions, session_id="s1", run_id="crash-run", queue=q, chunk=1
    )
    q.close()
print("xml_calls", xml_calls)

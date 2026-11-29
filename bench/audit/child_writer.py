"""A09 child: a second corpus writer."""

import sys

sys.path.insert(0, "/tmp/lise-audit-hy4")
import pathlib
import time

from lise.kernel import SqliteKernel
from lise.models import Paper
from lise.service import attach_paper

ready = pathlib.Path(sys.argv[2])
while not ready.exists():
    time.sleep(0.02)
with SqliteKernel(sys.argv[1]) as k:
    attach_paper(
        k,
        Paper(title="Second writer", authors=("B",), year=2024, pmid="424242"),
        session_id="other",
    )
print("child committed")

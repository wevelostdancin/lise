"""CLI: the plan is printable, a stored run replays without an extractor."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from helpers import FakeExtractor, make_paper

from lise.artifacts import FileArtifactStore
from lise.kernel import SqliteKernel
from lise_lake.retriever import LakeRetriever
from lise_lake.store import LakeStore
from lise_swarm.cli import main
from lise_swarm.engine import ResearchSwarm
from lise_swarm.models import ResearchQuery


def test_plan_command_prints_the_plan(capsys) -> None:
    assert main(["plan", "--question", "Does ketogenic diet reduce tumour volume?"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["domain"] == "biomed"
    assert "tumour" in payload["terms"]


def test_replay_command_reads_a_manifest(tmp_path: Path, capsys) -> None:
    db = tmp_path / "swarm.db"
    artifacts_root = tmp_path / "artifacts"
    artifacts = FileArtifactStore(artifacts_root)
    lake = LakeStore(tmp_path / "lake.db")
    lake.upsert_works(
        [
            {
                "work_id": "W1",
                "doi": "10.1000/cli",
                "title": "ketogenic diet tumour study",
                "abstract": "ketogenic diet tumour study",
                "year": 2020,
            }
        ]
    )
    with SqliteKernel(db) as kernel:
        make_paper(
            kernel,
            artifacts,
            doi="10.1000/cli",
            text="Results: ketogenic diet reduced tumour volume.\n",
        )
        swarm = ResearchSwarm(
            kernel,
            artifacts,
            extractor=FakeExtractor(),
            retriever=LakeRetriever(lake),
            session_id="s1",
        )
        result = asyncio.run(swarm.run(ResearchQuery("ketogenic diet tumour")))
    lake.close()
    assert (
        main(
            [
                "replay",
                "--db",
                str(db),
                "--run-id",
                result.run_id,
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["run_id"] == result.run_id
    assert payload["manifest_sha256"] == result.manifest_sha256
    assert payload["spend_summary"]["extractor_calls"] == 1

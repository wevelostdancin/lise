"""Restart: history and old runs live in the database, not in memory."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient
from web_helpers import complete_run

from lise.artifacts import FileArtifactStore
from lise.kernel import SqliteKernel
from lise_swarm.engine import ResearchSwarm
from lise_web.app import create_app
from lise_web.demo import seed_demo_data
from lise_web.services import FakeBioProvider, WebServices


def _restart(work: Path, services: WebServices) -> tuple[WebServices, SqliteKernel]:
    """A second deployment over the same database: new store, new registry."""
    kernel = SqliteKernel(work / "corpus.db")
    artifacts = FileArtifactStore(work / "artifacts")

    def swarm_factory() -> ResearchSwarm:
        return ResearchSwarm(kernel, artifacts, session_id="web")

    return (
        replace(
            services,
            store=kernel,
            artifacts=artifacts,
            swarm_factory=swarm_factory,
            demo=False,
            demo_topic_id="",
            demo_paper_ids=(),
            demo_bio_curies=(),
            frontend_dist=None,
            bio=FakeBioProvider(enabled=False),
            grounder=None,
            model_name="",
            model_configured=False,
        ),
        kernel,
    )


def test_restart_keeps_history_and_rebuilds_the_matrix(tmp_path: Path) -> None:
    work = tmp_path / "work"
    services = seed_demo_data(work)
    with TestClient(create_app(services)) as client:
        run_id, summary = complete_run(client, services)
        before = client.get(f"/api/runs/{run_id}/matrix").json()
        assert summary["status"] == "completed"

    restarted, kernel = _restart(work, services)
    try:
        with TestClient(create_app(restarted)) as client:
            runs = client.get("/api/runs").json()["runs"]
            assert len(runs) == 1
            assert runs[0]["question"] == summary["question"]
            assert runs[0]["status"] == "completed"
            restored_id = runs[0]["run_id"]

            detail = client.get(f"/api/runs/{restored_id}").json()
            assert detail["status"] == "completed"
            assert detail["restored"] is True
            assert detail["manifest_sha256"] == summary["manifest_sha256"]
            assert detail["spend"] == summary["spend"]
            assert detail["spend_live"]["prompt_tokens"] == detail["spend"]["prompt_tokens"]
            # Lazy replay rebuilt the same read model, not a remembered one.
            after = client.get(f"/api/runs/{restored_id}/matrix").json()
            assert after["pairs"] == before["pairs"]
            assert after["summary"] == before["summary"]
            assert client.get(f"/api/runs/{restored_id}/prisma").json()["summary"]
    finally:
        kernel.close()


def test_restart_twice_does_not_duplicate_history(tmp_path: Path) -> None:
    work = tmp_path / "work"
    services = seed_demo_data(work)
    with TestClient(create_app(services)) as client:
        complete_run(client, services)
    for _ in range(2):
        restarted, kernel = _restart(work, services)
        try:
            with TestClient(create_app(restarted)) as client:
                runs = client.get("/api/runs").json()["runs"]
                assert len(runs) == 1
        finally:
            kernel.close()


def test_a_tampered_manifest_is_not_replayed_as_a_success(tmp_path: Path) -> None:
    work = tmp_path / "work"
    services = seed_demo_data(work)
    with TestClient(create_app(services)) as client:
        _run_id, summary = complete_run(client, services)
    assert summary["status"] == "completed"

    with services.store.write_transaction() as conn:
        row = conn.execute("SELECT id, payload FROM corpus_runs").fetchone()
        swarm_id = str(row["id"])
        payload = json.loads(row["payload"])
        payload["plan"]["question"] = "a different question"
        conn.execute(
            "UPDATE corpus_runs SET payload = ? WHERE id = ?",
            (json.dumps(payload, ensure_ascii=False, sort_keys=True), swarm_id),
        )

    restarted, kernel = _restart(work, services)
    try:
        with TestClient(create_app(restarted)) as client:
            restored_id = client.get("/api/runs").json()["runs"][0]["run_id"]
            detail = client.get(f"/api/runs/{restored_id}").json()
            assert detail["status"] == "failed"
            assert detail["error"] == "manifest_mismatch"
    finally:
        kernel.close()


def test_history_is_newest_first_after_restart(tmp_path: Path) -> None:
    work = tmp_path / "work"
    services = seed_demo_data(work)
    with TestClient(create_app(services)) as client:
        for question in ("first restored question", "second restored question"):
            response = client.post("/api/runs", json={"question": question, "paper_ids": []})
            run_id = response.json()["run_id"]
            for _ in range(400):
                if client.get(f"/api/runs/{run_id}").json()["status"] != "running":
                    break
    restarted, kernel = _restart(work, services)
    try:
        with TestClient(create_app(restarted)) as client:
            runs = client.get("/api/runs").json()["runs"]
            assert [item["question"] for item in runs] == [
                "second restored question",
                "first restored question",
            ]
    finally:
        kernel.close()


class _CountingReplay:
    """A swarm whose replay calls are counted: lazy means at most one."""

    def __init__(
        self, kernel: SqliteKernel, artifacts: FileArtifactStore, calls: list[str]
    ) -> None:
        self._real = ResearchSwarm(kernel, artifacts, session_id="web")
        self._calls = calls

    def replay(self, run_id: str) -> object:
        self._calls.append(run_id)
        return self._real.replay(run_id)


class _ReplayBroken:
    """A swarm whose replay crashes: the result state must be honest."""

    def replay(self, run_id: str) -> object:
        raise RuntimeError("the manifest table disappeared")


def test_a_tampered_manifest_never_serves_run_content(tmp_path: Path) -> None:
    work = tmp_path / "work"
    services = seed_demo_data(work)
    with TestClient(create_app(services)) as client:
        _run_id, summary = complete_run(client, services)
    assert summary["status"] == "completed"

    with services.store.write_transaction() as conn:
        row = conn.execute("SELECT id, payload FROM corpus_runs").fetchone()
        payload = json.loads(row["payload"])
        payload["plan"]["question"] = "a different question"
        conn.execute(
            "UPDATE corpus_runs SET payload = ? WHERE id = ?",
            (json.dumps(payload, ensure_ascii=False, sort_keys=True), str(row["id"])),
        )

    restarted, kernel = _restart(work, services)
    try:
        with TestClient(create_app(restarted)) as client:
            # The history is truthful before anyone opens the run.
            listed = client.get("/api/runs").json()["runs"]
            assert listed[0]["status"] == "failed"
            restored_id = listed[0]["run_id"]
            # The matrix is the first read here on purpose: it must not be
            # served just because the summary was never opened.
            for path in (
                f"/api/runs/{restored_id}/matrix",
                f"/api/runs/{restored_id}/contexts",
                f"/api/runs/{restored_id}/falsification",
                f"/api/runs/{restored_id}/prisma",
                f"/api/runs/{restored_id}/bio",
                f"/api/runs/{restored_id}/bibtex",
                f"/api/runs/{restored_id}/pack",
            ):
                response = client.get(path)
                assert response.status_code == 409, (path, response.status_code, response.text)
                assert "manifest" in response.json()["detail"]
            summary_body = client.get(f"/api/runs/{restored_id}").json()
            assert summary_body["status"] == "failed"
            assert summary_body["error"] == "manifest_mismatch"
    finally:
        kernel.close()


def test_replay_happens_once_for_repeated_reads(tmp_path: Path) -> None:
    work = tmp_path / "work"
    services = seed_demo_data(work)
    with TestClient(create_app(services)) as client:
        complete_run(client, services)

    calls: list[str] = []
    restarted, kernel = _restart(work, services)
    counting = replace(
        restarted,
        swarm_factory=lambda: _CountingReplay(kernel, restarted.artifacts, calls),  # type: ignore[arg-type,return-value]
    )
    try:
        with TestClient(create_app(counting)) as client:
            restored_id = client.get("/api/runs").json()["runs"][0]["run_id"]
            for _ in range(3):
                assert client.get(f"/api/runs/{restored_id}").json()["status"] == "completed"
            assert client.get(f"/api/runs/{restored_id}/matrix").status_code == 200
        assert calls == [restored_id], "a lazy replay must not re-run on every read"
    finally:
        kernel.close()


def test_a_replay_crash_is_an_honest_unavailable_state(tmp_path: Path) -> None:
    work = tmp_path / "work"
    services = seed_demo_data(work)
    with TestClient(create_app(services)) as client:
        complete_run(client, services)
    restarted, kernel = _restart(work, services)
    broken = replace(restarted, swarm_factory=lambda: _ReplayBroken())  # type: ignore[arg-type,return-value]
    try:
        with TestClient(create_app(broken)) as client:
            restored_id = client.get("/api/runs").json()["runs"][0]["run_id"]
            body = client.get(f"/api/runs/{restored_id}").json()
            assert body["status"] == "failed"
            assert body["error"] == "manifest_unavailable"
            assert "the manifest table disappeared" not in str(body)
            assert client.get(f"/api/runs/{restored_id}/matrix").status_code == 409
    finally:
        kernel.close()

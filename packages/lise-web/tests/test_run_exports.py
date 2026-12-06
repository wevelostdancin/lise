"""Run-scoped export: BibTeX and a verifiable pack without a topic id."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

from fastapi.testclient import TestClient
from web_helpers import complete_run

from lise.kernel import SqliteKernel
from lise.packs import import_pack, verify_pack
from lise_web.services import WebServices


def test_run_bibtex_covers_the_run_pool(client: TestClient, services: WebServices) -> None:
    run_id, _summary = complete_run(client, services)
    response = client.get(f"/api/runs/{run_id}/bibtex")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/plain")
    text = response.text
    assert "@article" in text
    # One entry per paper the run was given, not per paper with a claim.
    assert text.count("@article{") == len(services.demo_paper_ids)


def test_run_pack_verifies_and_imports_into_a_clean_database(
    client: TestClient, services: WebServices, tmp_path: Path
) -> None:
    run_id, _summary = complete_run(client, services)
    response = client.get(f"/api/runs/{run_id}/pack")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/gzip"
    assert "attachment" in response.headers["content-disposition"]

    archive = tmp_path / "run.lise-pack.tar.gz"
    archive.write_bytes(response.content)
    verification = verify_pack(archive)
    assert verification.valid, verification.problems
    assert verification.manifest.counts["claim"] >= 1

    target = SqliteKernel(tmp_path / "fresh.db")
    try:
        report = import_pack(target, archive)
        assert report.imported["claim"] >= 1
        assert report.imported["paper"] >= 1
    finally:
        target.close()

    with tarfile.open(fileobj=io.BytesIO(response.content), mode="r:gz") as tar:
        manifest = json.loads(tar.extractfile("manifest.json").read())  # type: ignore[union-attr]
    assert manifest["counts"]["claim"] == verification.manifest.counts["claim"]


def test_run_pack_does_not_leak_a_neighbouring_run(
    client: TestClient, services: WebServices, tmp_path: Path
) -> None:
    first_pool = list(services.demo_paper_ids[:2])
    second_pool = list(services.demo_paper_ids[2:4])
    first_id, _ = complete_run(client, services, paper_ids=first_pool)
    second_id, _ = complete_run(client, services, paper_ids=second_pool)
    assert first_id != second_id

    response = client.get(f"/api/runs/{first_id}/pack")
    assert response.status_code == 200
    with tarfile.open(fileobj=io.BytesIO(response.content), mode="r:gz") as tar:
        rows = [
            json.loads(line)
            for line in tar.extractfile("entities.jsonl").read().decode("utf-8").splitlines()  # type: ignore[union-attr]
            if line.strip()
        ]
    claims = [row for row in rows if row["kind"] == "claim"]
    assert claims
    assert {row["payload"]["paper_id"] for row in claims} <= set(first_pool)
    assert {row["payload"]["lineage"]["run_id"] for row in claims} == (
        {claims[0]["payload"]["lineage"]["run_id"]}
    )


def test_export_of_a_running_run_is_refused(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from lise_web.app import create_app
    from lise_web.demo import seed_demo_data

    services = seed_demo_data(tmp_path / "slow", pace_seconds=0.3)
    with TestClient(create_app(services)) as slow_client:
        created = slow_client.post(
            "/api/runs",
            json={"question": services.demo_question, "paper_ids": list(services.demo_paper_ids)},
        )
        run_id = created.json()["run_id"]
        assert slow_client.get(f"/api/runs/{run_id}/bibtex").status_code == 409
        assert slow_client.get(f"/api/runs/{run_id}/pack").status_code == 409


class _FailAfterTheWaves:
    """The real run finishes, then the task crashes: claims exist, no manifest."""

    def __init__(self, real: object) -> None:
        self._real = real

    async def run(self, *args: object, **kwargs: object) -> object:
        await self._real.run(*args, **kwargs)  # type: ignore[attr-defined]
        raise RuntimeError("crash after the waves")


def test_failed_run_exports_the_claims_it_wrote(tmp_path: Path) -> None:
    from dataclasses import replace

    from lise_web.app import create_app
    from lise_web.demo import seed_demo_data

    services = seed_demo_data(tmp_path / "work")
    real_factory = services.swarm_factory
    services = replace(services, demo=False, frontend_dist=None)
    services = replace(services, swarm_factory=lambda: _FailAfterTheWaves(real_factory()))  # type: ignore[arg-type,return-value]
    with TestClient(create_app(services)) as client:
        run_id = client.post(
            "/api/runs",
            json={"question": services.demo_question, "paper_ids": list(services.demo_paper_ids)},
        ).json()["run_id"]
        body: dict = {}
        for _ in range(400):
            body = client.get(f"/api/runs/{run_id}").json()
            if body["status"] != "running":
                break
        assert body["status"] == "failed", body
        pack = client.get(f"/api/runs/{run_id}/pack")
        assert pack.status_code == 200, pack.text
    with tarfile.open(fileobj=io.BytesIO(pack.content), mode="r:gz") as tar:
        rows = [
            json.loads(line)
            for line in tar.extractfile("entities.jsonl").read().decode("utf-8").splitlines()  # type: ignore[union-attr]
            if line.strip()
        ]
    claims = [row for row in rows if row["kind"] == "claim"]
    assert claims, "a failed run must export the claims it already wrote"
    lineages = {str(row["payload"]["lineage"]["run_id"]) for row in claims}
    assert len(lineages) == 1 and lineages != {""}, lineages


def test_unknown_run_export_is_404(client: TestClient) -> None:
    assert client.get("/api/runs/nope/bibtex").status_code == 404
    assert client.get("/api/runs/nope/pack").status_code == 404

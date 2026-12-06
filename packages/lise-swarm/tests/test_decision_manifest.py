"""13.B — audit replay pins the decision journal; legacy manifests stay readable."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace

import pytest
from helpers import FakeExtractor, make_paper

from lise.artifacts import InMemoryArtifactStore
from lise.decisions import REASON_CODES, list_decisions
from lise.kernel import SqliteKernel
from lise.llm import LlmConfig
from lise.models import ValidationError
from lise_swarm.engine import ResearchSwarm
from lise_swarm.models import ResearchQuery


class ConfiguredExtractor(FakeExtractor):
    config = LlmConfig(model="real-model", base_url="https://provider.example/v1", seed=7)


class CachedExtractor(FakeExtractor):
    def complete(self, prompt):  # type: ignore[no-untyped-def]
        return replace(super().complete(prompt), cached=True)


def _run(kernel: SqliteKernel, artifacts: InMemoryArtifactStore, extractor=None):
    paper_id = make_paper(kernel, artifacts, doi="10.13/decision")
    engine = ResearchSwarm(
        kernel, artifacts, extractor=extractor or FakeExtractor(), session_id="s1"
    )
    result = asyncio.run(engine.run(ResearchQuery("ketogenic diet tumour"), paper_ids=[paper_id]))
    return engine, result


def test_manifest_v2_pins_decisions_and_honest_run_metadata(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    engine, result = _run(kernel, artifacts, ConfiguredExtractor())
    payload = engine.verify_run(result.run_id)
    assert payload["format"] == "lise.swarm/2"
    context = payload["call_context"]
    assert context["model"] == "real-model" and context["seed"] == 7
    assert context["provider"] == "provider.example"
    assert context["decisions_count"] == len(list_decisions(kernel, result.run_id))
    assert context["decisions_sha256"]
    run = kernel.get_run(result.run_id)
    assert run["model"] == "real-model" and run["seed"] == "7"
    assert run["prompt_version"] and run["spend_usd"] == 0.0
    rows = [row for row in list_decisions(kernel, result.run_id) if row["stage"] == "extract"]
    assert rows and rows[0]["call_digest"] and rows[0]["model"] == "fake"
    assert rows[0]["prompt_tokens"] > 0


def test_rejected_claims_are_explained_without_a_citation(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    _engine, result = _run(kernel, artifacts, FakeExtractor(bad_claims=1))
    rows = list_decisions(kernel, result.run_id)
    refused = [
        row for row in rows if row["subject_kind"] == "claim" and row["action"] == "rejected"
    ]
    assert refused and refused[0]["reason_code"] in REASON_CODES
    assert refused[0]["reason"] and refused[0]["citation_token"] == ""


def test_cache_hit_is_recorded_as_cached(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    _engine, result = _run(kernel, artifacts, CachedExtractor())
    rows = [row for row in list_decisions(kernel, result.run_id) if row["stage"] == "extract"]
    assert rows and all(row["cached"] for row in rows)


def test_tampered_decision_breaks_verify_and_audit_replay(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    engine, result = _run(kernel, artifacts)
    first = list_decisions(kernel, result.run_id)[0]
    with kernel.write_transaction() as conn:
        conn.execute("DROP TRIGGER agent_decisions_no_update")
        conn.execute("UPDATE agent_decisions SET reason = 'tampered' WHERE id = ?", (first["id"],))
        conn.execute(
            "CREATE TRIGGER agent_decisions_no_update BEFORE UPDATE ON agent_decisions"
            " BEGIN SELECT RAISE(ABORT, 'agent_decisions is append-only: update'); END"
        )
    with pytest.raises(ValidationError):
        engine.verify_run(result.run_id)
    with pytest.raises(ValidationError):
        engine.replay(result.run_id)


def test_legacy_v1_manifest_is_readable_but_unpinned(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    engine, result = _run(kernel, artifacts)
    payload = engine.verify_run(result.run_id)
    legacy = {
        key: value
        for key, value in payload.items()
        if key not in ("manifest_sha256", "call_context")
    }
    legacy["format"] = "lise.swarm/1"
    body = json.dumps(legacy, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    legacy["manifest_sha256"] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    with kernel.write_transaction() as conn:
        conn.execute(
            "UPDATE corpus_runs SET payload = ? WHERE id = ?",
            (json.dumps(legacy, ensure_ascii=False, sort_keys=True), result.run_id),
        )
    assert engine.verify_run(result.run_id)["format"] == "lise.swarm/1"
    assert engine.replay(result.run_id).pinned is False

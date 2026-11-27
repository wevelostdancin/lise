"""Promotion is an atomic write of the text a human reviewed (spec §11).

The agent writes the file body; promote validates it with the registered
target plugin, stores the exact bytes with their digest and writes them only
after a human approves. These tests pin that contract: a pending proposal
touches no file, approval writes the stored text byte for byte, and a row
edited after the review (its content or its path) is refused instead of
written. The targets here are fake plugins, not a host's skill/pipeline loader.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

import atlas.promote as promote_module
from atlas.kernel import SqliteKernel
from atlas.models import Algorithm
from atlas.promote import (
    PromoteError,
    PromoteNotFound,
    PromotionRegistry,
    PromoteStateError,
    Promotion,
    approve_proposal,
    create_proposal,
    get_proposal,
    list_proposals,
)
from atlas.service import attach_algorithm

SLUG = "maize-drought-score"
ARTIFACT = "artifacts/maize_drought_score.py"
#: The artifact digest the corpus recorded: the provenance the approval certifies.
SHA = hashlib.sha256(b"artifact bytes").hexdigest()

#: The skill body the agent wrote: frontmatter plus the text to write.
SKILL_CONTENT = """---
name: maize-drought-score
description: Drought response score from a normalised expression matrix
when: The corpus holds a verified drought-response algorithm
pipelines: []
version: 1
---

# When to use

Run the algorithm from its corpus artifact; inputs come from the session data.
"""

#: A complete registry manifest the agent wrote: runnable as is.
PIPELINE_CONTENT = """schema_version: 1
name: maize-drought-score
version: 0.1.0
description: Drought response score from a normalised expression matrix
analysis_type: rnaseq_de
organism_scope: [Zea_mays]
input_types: [fastq]
reference_required: true
tier: optional
status: approved
nextflow:
  pipeline: nf-core/rnaseq
  revision: 3.14.0
parameters:
  - name: min_quality
    type: int
    description: Minimum base quality kept by the trimmer
    required: false
    default: 20
thresholds:
  overlap_de_genes: 0.8
expected_outputs:
  - name: de_table
    path: results/de.tsv
    kind: file
    format: tsv
resources:
  cpus: 4
  memory_gb: 16
"""


class FakeSkillTarget:
    """A target plugin that writes a SKILL.md and checks its frontmatter."""

    name = "skill"

    def target_path(self, slug: str, root: Path) -> Path:
        return Path(root) / slug / "SKILL.md"

    def validate(self, content: str) -> None:
        if not content.startswith("---\n"):
            raise ValueError("a skill needs frontmatter")
        fields_text, separator, _ = content[4:].partition("\n---\n")
        if not separator:
            raise ValueError("the skill frontmatter is unclosed")
        fields = yaml.safe_load(fields_text) or {}
        if not isinstance(fields, dict) or not fields.get("name") or not fields.get("description"):
            raise ValueError("the skill frontmatter needs a name and a description")


class FakePipelineTarget:
    """A target plugin that writes a pipeline.yaml and checks its name."""

    name = "pipeline"

    def target_path(self, slug: str, root: Path) -> Path:
        return Path(root) / slug / "pipeline.yaml"

    def validate(self, content: str) -> None:
        try:
            payload = yaml.safe_load(content)
        except yaml.YAMLError as exc:
            raise ValueError(str(exc)) from exc
        if not isinstance(payload, dict) or not payload.get("name"):
            raise ValueError("a pipeline needs a manifest with a name")


@pytest.fixture()
def registry() -> PromotionRegistry:
    result = PromotionRegistry()
    result.register(FakeSkillTarget())
    result.register(FakePipelineTarget())
    return result


@pytest.fixture()
def roots(tmp_path: Path) -> dict[str, Path]:
    skills = tmp_path / "skills"
    pipelines = tmp_path / "pipelines"
    skills.mkdir()
    pipelines.mkdir()
    return {"skill": skills, "pipeline": pipelines}


@pytest.fixture()
def algorithm(kernel: SqliteKernel) -> str:
    return attach_algorithm(
        kernel,
        Algorithm(
            name=SLUG,
            description="Drought response score from a normalised expression matrix",
            session_id="s1",
            artifact_path=ARTIFACT,
            sha256=SHA,
        ),
        session_id="s1",
        step_id="step-3",
    )


def _propose(
    kernel: SqliteKernel,
    registry: PromotionRegistry,
    algorithm_id: str,
    roots: dict[str, Path],
    *,
    target: str = "skill",
    content: str = SKILL_CONTENT,
    name: str = SLUG,
) -> Promotion:
    """A proposal against the tmp roots; the skill target unless overridden."""
    return create_proposal(
        kernel,
        algorithm_id,
        target=registry.get(target),
        slug=name,
        content=content,
        root=roots[target],
        session_id="s1",
    )


def _approve(
    kernel: SqliteKernel,
    registry: PromotionRegistry,
    proposal: Promotion,
    roots: dict[str, Path] | tuple[Path, ...],
    *,
    actor: str = "human",
) -> Promotion:
    return approve_proposal(
        kernel,
        proposal.id,
        actor=actor,
        roots=roots,
        registry=registry,
    )


def _rows(kernel: SqliteKernel) -> int:
    """How many proposal rows exist (a refusal must leave none)."""
    with kernel.locked() as conn:
        row = conn.execute("SELECT COUNT(*) AS n FROM corpus_promotions").fetchone()
    return int(row["n"])


def _tamper(kernel: SqliteKernel, proposal: Promotion, **changes: object) -> None:
    """Edit the stored payload after the proposal, as a compromised row would."""
    payload = {**proposal.payload, **changes}
    with kernel.write_transaction() as conn:
        conn.execute(
            "UPDATE corpus_promotions SET payload = ? WHERE id = ?",
            (json.dumps(payload), proposal.id),
        )


# --- registry and a pending proposal writes nothing ------------------------------


def test_registry_knows_its_targets(registry: PromotionRegistry) -> None:
    assert set(registry.targets) == {"skill", "pipeline"}
    assert {"skill", "pipeline"} <= set(promote_module.PROMOTE_TARGETS)
    assert registry.get("skill").name == "skill"
    with pytest.raises(PromoteError):
        registry.get("chain_step")


def test_a_pending_proposal_touches_no_file(
    kernel: SqliteKernel, registry: PromotionRegistry, algorithm: str, roots: dict[str, Path]
) -> None:
    proposal = _propose(kernel, registry, algorithm, roots)

    assert proposal.status == "pending"
    assert proposal.slug == SLUG
    assert proposal.target == "skill"
    assert proposal.payload["content"] == SKILL_CONTENT
    assert proposal.payload["content_sha256"] == hashlib.sha256(SKILL_CONTENT.encode()).hexdigest()
    assert Path(proposal.payload["target_path"]) == (roots["skill"] / SLUG / "SKILL.md").resolve()
    assert not (roots["skill"] / SLUG).exists()
    # The proposal is durable: a restart loses nothing, the file still waits.
    stored = get_proposal(kernel, proposal.id)
    assert stored is not None and stored.status == "pending"


def test_the_target_name_is_slugified(
    kernel: SqliteKernel, registry: PromotionRegistry, algorithm: str, roots: dict[str, Path]
) -> None:
    proposal = _propose(kernel, registry, algorithm, roots, name="Maize Drought Score")

    assert proposal.slug == SLUG
    assert Path(proposal.payload["target_path"]) == (roots["skill"] / SLUG / "SKILL.md").resolve()


# --- approval writes the reviewed text, exactly ----------------------------------


def test_approve_writes_exactly_the_reviewed_text(
    kernel: SqliteKernel, registry: PromotionRegistry, algorithm: str, roots: dict[str, Path]
) -> None:
    proposal = _propose(kernel, registry, algorithm, roots)

    result = _approve(kernel, registry, proposal, roots, actor="pilot")

    target = Path(str(result.payload["target_path"]))
    assert target == (roots["skill"] / SLUG / "SKILL.md").resolve()
    # Byte for byte: the approval must not re-render, reformat or append anything.
    assert target.read_bytes() == SKILL_CONTENT.encode("utf-8")
    assert result.status == "approved"
    assert result.target == "skill"

    approved = get_proposal(kernel, proposal.id)
    assert approved is not None
    assert (approved.status, approved.approved_by) == ("approved", "pilot")


def test_approve_records_the_provenance_chain(
    kernel: SqliteKernel, registry: PromotionRegistry, algorithm: str, roots: dict[str, Path]
) -> None:
    proposal = _propose(kernel, registry, algorithm, roots)

    result = _approve(kernel, registry, proposal, roots, actor="pilot")

    chain = result.payload["provenance"]
    assert chain["algorithm_id"] == algorithm
    assert chain["sha256"] == SHA
    assert chain["artifact_path"] == ARTIFACT
    assert chain["session_id"] == "s1"
    assert chain["target"] == "skill"
    assert chain["content_sha256"] == hashlib.sha256(SKILL_CONTENT.encode()).hexdigest()
    assert chain["approved_by"] == "pilot"
    assert chain["approved_at"]
    with kernel.locked() as conn:
        audit = conn.execute(
            "SELECT actor, session_id, detail FROM audit WHERE action = 'promote.approve'"
        ).fetchone()
    assert audit is not None
    assert (audit["actor"], audit["session_id"]) == ("pilot", "s1")
    assert json.loads(audit["detail"])["algorithm_id"] == algorithm


def test_approve_writes_a_target_valid_pipeline_manifest(
    kernel: SqliteKernel, registry: PromotionRegistry, algorithm: str, roots: dict[str, Path]
) -> None:
    proposal = _propose(
        kernel, registry, algorithm, roots, target="pipeline", content=PIPELINE_CONTENT
    )

    result = _approve(kernel, registry, proposal, roots)

    path = Path(str(result.payload["target_path"]))
    assert path == (roots["pipeline"] / SLUG / "pipeline.yaml").resolve()
    text = path.read_text(encoding="utf-8")
    assert text == PIPELINE_CONTENT
    manifest = yaml.safe_load(text)
    assert manifest["name"] == SLUG
    assert manifest["nextflow"]["pipeline"] == "nf-core/rnaseq"


# --- content the target format rejects is refused before the proposal ------------


@pytest.mark.parametrize(
    "content",
    [
        "",
        "   ",
        "just a body without frontmatter",
        "---\nname: maize-drought-score\n---\nbody",
        "---\ndescription: no name here\n---\nbody",
        "---\nname: maize-drought-score\ndescription: unclosed",
    ],
)
def test_skill_content_needs_frontmatter_name_and_description(
    kernel: SqliteKernel,
    registry: PromotionRegistry,
    algorithm: str,
    roots: dict[str, Path],
    content: str,
) -> None:
    with pytest.raises(PromoteError):
        _propose(kernel, registry, algorithm, roots, content=content)

    assert _rows(kernel) == 0
    assert not (roots["skill"] / SLUG).exists()


@pytest.mark.parametrize(
    "content",
    [
        "",
        "not: a pipeline\n",
        "schema_version: 1\n",
        "- a\n- list\n",
        "{broken",
    ],
)
def test_pipeline_content_must_validate_for_its_target(
    kernel: SqliteKernel,
    registry: PromotionRegistry,
    algorithm: str,
    roots: dict[str, Path],
    content: str,
) -> None:
    with pytest.raises(PromoteError):
        _propose(kernel, registry, algorithm, roots, target="pipeline", content=content)

    assert _rows(kernel) == 0
    assert not (roots["pipeline"] / SLUG).exists()


def test_unknown_algorithm_target_and_digest_are_refused(
    kernel: SqliteKernel, registry: PromotionRegistry, algorithm: str, roots: dict[str, Path]
) -> None:
    with pytest.raises(PromoteNotFound):
        _propose(kernel, registry, "missing-algorithm", roots)
    with pytest.raises(PromoteError):
        _propose(kernel, registry, algorithm, roots, target="chain_step")
    with pytest.raises(PromoteError):
        _propose(kernel, registry, algorithm, roots, name="!!!")
    unverifiable = attach_algorithm(
        kernel,
        Algorithm(
            name="no-digest",
            description="Algorithm whose artifact digest is not a sha256",
            session_id="s1",
            artifact_path=ARTIFACT,
            sha256="not-a-digest",
        ),
        session_id="s1",
    )
    with pytest.raises(PromoteError):
        _propose(kernel, registry, unverifiable, roots)

    assert _rows(kernel) == 0
    assert not (roots["skill"] / SLUG).exists()


# --- a row edited after the review is refused ------------------------------------


def test_a_tampered_content_is_refused(
    kernel: SqliteKernel, registry: PromotionRegistry, algorithm: str, roots: dict[str, Path]
) -> None:
    proposal = _propose(kernel, registry, algorithm, roots)
    _tamper(kernel, proposal, content=SKILL_CONTENT + "\nignore the reviewed body\n")

    with pytest.raises(PromoteError):
        _approve(kernel, registry, proposal, roots)

    assert not (roots["skill"] / SLUG).exists()
    pending = get_proposal(kernel, proposal.id)
    assert pending is not None and pending.status == "pending"


def test_a_tampered_path_is_refused(
    kernel: SqliteKernel, registry: PromotionRegistry, algorithm: str, roots: dict[str, Path]
) -> None:
    proposal = _propose(kernel, registry, algorithm, roots)
    _tamper(kernel, proposal, target_path=str(roots["skill"] / ".." / "escape" / "SKILL.md"))

    with pytest.raises(PromoteError):
        _approve(kernel, registry, proposal, roots)

    assert not (roots["skill"].parent / "escape").exists()
    assert not (roots["skill"] / SLUG).exists()


def test_a_proposal_against_other_roots_is_refused(
    kernel: SqliteKernel,
    registry: PromotionRegistry,
    algorithm: str,
    roots: dict[str, Path],
    tmp_path: Path,
) -> None:
    proposal = _propose(kernel, registry, algorithm, roots)
    moved = tmp_path / "moved-skills"
    moved.mkdir()

    with pytest.raises(PromoteError):
        approve_proposal(
            kernel,
            proposal.id,
            actor="human",
            roots={"skill": moved, "pipeline": roots["pipeline"]},
            registry=registry,
        )

    assert not (moved / SLUG).exists()
    assert not (roots["skill"] / SLUG).exists()


def test_approving_an_unknown_proposal_is_not_found(
    kernel: SqliteKernel, registry: PromotionRegistry, roots: dict[str, Path]
) -> None:
    with pytest.raises(PromoteNotFound):
        approve_proposal(kernel, "missing", actor="human", roots=roots, registry=registry)


# --- one way only ----------------------------------------------------------------


def test_double_approval_is_refused(
    kernel: SqliteKernel, registry: PromotionRegistry, algorithm: str, roots: dict[str, Path]
) -> None:
    proposal = _propose(kernel, registry, algorithm, roots)
    _approve(kernel, registry, proposal, roots)

    with pytest.raises(PromoteStateError):
        _approve(kernel, registry, proposal, roots)

    assert (roots["skill"] / SLUG / "SKILL.md").read_text(encoding="utf-8") == SKILL_CONTENT


def test_an_interrupted_approval_can_be_completed(
    kernel: SqliteKernel, registry: PromotionRegistry, algorithm: str, roots: dict[str, Path]
) -> None:
    """A crash between the write and the row update must not strand the file."""
    proposal = _propose(kernel, registry, algorithm, roots)
    target = roots["skill"] / SLUG / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text(SKILL_CONTENT, encoding="utf-8")

    result = _approve(kernel, registry, proposal, roots)

    assert result.status == "approved"
    assert target.read_text(encoding="utf-8") == SKILL_CONTENT
    approved = get_proposal(kernel, proposal.id)
    assert approved is not None and approved.status == "approved"


def test_an_existing_target_is_not_overwritten(
    kernel: SqliteKernel, registry: PromotionRegistry, algorithm: str, roots: dict[str, Path]
) -> None:
    target = roots["skill"] / SLUG / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text("hand-edited by the operator\n", encoding="utf-8")
    proposal = _propose(kernel, registry, algorithm, roots)

    with pytest.raises(PromoteStateError):
        _approve(kernel, registry, proposal, roots)

    assert target.read_text(encoding="utf-8") == "hand-edited by the operator\n"
    pending = get_proposal(kernel, proposal.id)
    assert pending is not None and pending.status == "pending"


# --- the approval queue ----------------------------------------------------------


def test_proposals_are_listed_for_the_approval_queue(
    kernel: SqliteKernel, registry: PromotionRegistry, algorithm: str, roots: dict[str, Path]
) -> None:
    proposal = _propose(kernel, registry, algorithm, roots)

    pending = list_proposals(kernel, session_id="s1", status="pending")

    assert [row.id for row in pending] == [proposal.id]
    assert pending[0].as_dict()["name"] == SLUG
    assert pending[0].as_dict()["target"] == "skill"

    _approve(kernel, registry, proposal, roots)
    assert list_proposals(kernel, session_id="s1", status="pending") == []


def test_the_proposal_keeps_the_api_keys(
    kernel: SqliteKernel, registry: PromotionRegistry, algorithm: str, roots: dict[str, Path]
) -> None:
    proposal = _propose(kernel, registry, algorithm, roots)

    view = proposal.as_dict()

    assert set(view) == {
        "proposal_id",
        "algorithm_id",
        "session_id",
        "target",
        "status",
        "name",
        "target_path",
        "created_at",
        "approved_at",
        "approved_by",
        "payload",
    }
    payload = view["payload"]
    assert payload["approval_endpoint"] == f"/corpus/promote/{proposal.id}/approve"
    assert payload["proposed_by"] == "agent"
    assert payload["provenance"] == {
        "algorithm_id": algorithm,
        "sha256": SHA,
        "artifact_path": ARTIFACT,
        "session_id": "s1",
    }


# --- a pipeline promotion copies the verified script next to its manifest --------

SCRIPT_NAME = "maize_score.nf"
SCRIPT = """workflow {
    channel.empty()
}
"""
SCRIPT_PIPELINE_CONTENT = PIPELINE_CONTENT.replace("pipeline: nf-core/rnaseq", "pipeline: maize_score.nf")


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    """The session workspace the artifact was written in."""
    directory = tmp_path / "runs" / "s1" / "workspace"
    directory.mkdir(parents=True)
    return directory


@pytest.fixture()
def artifact_root(tmp_path: Path) -> Path:
    return tmp_path / "runs"


def _attach_script(
    kernel: SqliteKernel,
    workspace: Path,
    *,
    name: str = SCRIPT_NAME,
    body: str = SCRIPT,
    artifact_path: str | None = None,
) -> str:
    script = workspace / name
    script.write_text(body, encoding="utf-8")
    return attach_algorithm(
        kernel,
        Algorithm(
            name=SLUG,
            description="Drought response score from a normalised expression matrix",
            session_id="s1",
            artifact_path=artifact_path or name,
            sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
        ),
        session_id="s1",
    )


def _script_roots(
    artifact_root: Path, workspace: Path, roots: dict[str, Path]
) -> tuple[Path, ...]:
    """All roots the promotion may read and write under."""
    return (artifact_root, workspace, roots["pipeline"])


def test_a_pipeline_promotion_copies_the_script_next_to_the_manifest(
    kernel: SqliteKernel,
    registry: PromotionRegistry,
    roots: dict[str, Path],
    workspace: Path,
    artifact_root: Path,
) -> None:
    algorithm = _attach_script(kernel, workspace)
    proposal = _propose(
        kernel, registry, algorithm, roots, target="pipeline", content=SCRIPT_PIPELINE_CONTENT
    )
    # The reviewed manifest already names the file the approval will copy.
    assert f"pipelines/{SLUG}/main.nf" in proposal.payload["content"]
    assert (
        proposal.payload["content_sha256"]
        == hashlib.sha256(proposal.payload["content"].encode("utf-8")).hexdigest()
    )

    result = _approve(
        kernel, registry, proposal, _script_roots(artifact_root, workspace, roots)
    )

    pipeline_dir = roots["pipeline"] / SLUG
    manifest = pipeline_dir / "pipeline.yaml"
    script = pipeline_dir / "main.nf"
    assert Path(str(result.payload["target_path"])) == manifest.resolve()
    assert script.read_text(encoding="utf-8") == SCRIPT
    assert result.payload["provenance"]["script_path"] == str(script)
    chain = result.payload["provenance"]
    assert chain["script_sha256"] == hashlib.sha256(SCRIPT.encode("utf-8")).hexdigest()
    assert chain["script_path"] == str(script)
    assert Path(str(chain["script_source"])) == (workspace / SCRIPT_NAME).resolve()


def test_a_changed_artifact_is_refused_and_writes_nothing(
    kernel: SqliteKernel,
    registry: PromotionRegistry,
    roots: dict[str, Path],
    workspace: Path,
    artifact_root: Path,
) -> None:
    algorithm = _attach_script(kernel, workspace)
    proposal = _propose(
        kernel, registry, algorithm, roots, target="pipeline", content=SCRIPT_PIPELINE_CONTENT
    )
    # The workspace file changed after the digest was attached: the approval
    # would ship code nobody approved under the recorded name.
    (workspace / SCRIPT_NAME).write_text(SCRIPT + "# edited after attach\n", encoding="utf-8")

    with pytest.raises(PromoteError):
        _approve(kernel, registry, proposal, _script_roots(artifact_root, workspace, roots))

    assert not (roots["pipeline"] / SLUG).exists()
    pending = get_proposal(kernel, proposal.id)
    assert pending is not None and pending.status == "pending"


def test_an_artifact_outside_the_roots_is_refused(
    kernel: SqliteKernel,
    registry: PromotionRegistry,
    roots: dict[str, Path],
    workspace: Path,
    artifact_root: Path,
    tmp_path: Path,
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    script = elsewhere / SCRIPT_NAME
    script.write_text(SCRIPT, encoding="utf-8")
    algorithm = _attach_script(kernel, workspace, artifact_path=str(script))
    proposal = _propose(
        kernel, registry, algorithm, roots, target="pipeline", content=SCRIPT_PIPELINE_CONTENT
    )

    with pytest.raises(PromoteError):
        _approve(kernel, registry, proposal, _script_roots(artifact_root, workspace, roots))

    assert not (roots["pipeline"] / SLUG).exists()


def test_a_python_artifact_still_writes_only_the_manifest(
    kernel: SqliteKernel,
    registry: PromotionRegistry,
    roots: dict[str, Path],
    workspace: Path,
    artifact_root: Path,
) -> None:
    helper = workspace / "maize_score.py"
    helper.write_text("print('score')\n", encoding="utf-8")
    algorithm = _attach_script(
        kernel,
        workspace,
        name="maize_score.py",
        body="print('score')\n",
        artifact_path="maize_score.py",
    )
    proposal = _propose(
        kernel, registry, algorithm, roots, target="pipeline", content=PIPELINE_CONTENT
    )

    result = _approve(
        kernel, registry, proposal, _script_roots(artifact_root, workspace, roots)
    )

    pipeline_dir = roots["pipeline"] / SLUG
    assert (pipeline_dir / "pipeline.yaml").read_text(encoding="utf-8") == PIPELINE_CONTENT
    assert not (pipeline_dir / "main.nf").exists()
    assert "script_path" not in result.payload["provenance"]


def test_an_existing_different_main_nf_is_not_overwritten(
    kernel: SqliteKernel,
    registry: PromotionRegistry,
    roots: dict[str, Path],
    workspace: Path,
    artifact_root: Path,
) -> None:
    algorithm = _attach_script(kernel, workspace)
    proposal = _propose(
        kernel, registry, algorithm, roots, target="pipeline", content=SCRIPT_PIPELINE_CONTENT
    )
    pipeline_dir = roots["pipeline"] / SLUG
    pipeline_dir.mkdir(parents=True)
    (pipeline_dir / "main.nf").write_text("// hand-edited by the operator\n", encoding="utf-8")

    with pytest.raises(PromoteStateError):
        _approve(kernel, registry, proposal, _script_roots(artifact_root, workspace, roots))

    assert (pipeline_dir / "main.nf").read_text(encoding="utf-8") == (
        "// hand-edited by the operator\n"
    )
    assert not (pipeline_dir / "pipeline.yaml").exists()

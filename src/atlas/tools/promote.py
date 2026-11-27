"""The promote tool: propose an algorithm promotion; a human approves it (§11).

The tool never writes the target file. The agent writes the body itself (a
SKILL.md with frontmatter, or a complete pipeline.yaml) and passes its exact
text as "content"; the tool validates that text against the target format and
records a durable pending proposal carrying the bytes and their sha256. A human
approves it through the endpoint, and only then does the file appear.

The READ effect is deliberate: the free profile asks for no approval of reads,
so no autonomy preset can turn the proposal into an automatic write -- only the
human approval endpoint writes.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import Field

from atlas.kernel import AtlasStore
from atlas.promote import PromoteError, PromoteNotFound, PromotionRegistry, create_proposal
from atlas.tools.base import (
    TOOL_ERROR,
    ToolArgs,
    ToolEffect,
    ToolRegistry,
    ToolResult,
    ToolSpec,
)

__all__ = ["PROMOTION_REFUSED", "UNKNOWN_ALGORITHM", "PromoteArgs", "PromoteTools"]

logger = logging.getLogger(__name__)

#: No corpus algorithm with this id (the model must search the corpus first).
UNKNOWN_ALGORITHM = "unknown_algorithm"
#: The proposal itself is refused (unknown target, bad name, rejected content).
PROMOTION_REFUSED = "promotion_refused"


class PromoteArgs(ToolArgs):
    """What the model may send: the algorithm, the form, and the file body."""

    algorithm_id: str = Field(
        min_length=1,
        description="Corpus algorithm id (from a corpus search or a notebook run).",
    )
    target: Literal["skill", "pipeline"] = Field(
        description=(
            "Form the algorithm takes: 'skill' (skills/<name>/SKILL.md) or "
            "'pipeline' (pipelines/<name>/pipeline.yaml)."
        )
    )
    name: str = Field(
        min_length=1,
        description=(
            "Target name (lowercase letters, digits, hyphens); it becomes the "
            "directory under skills/ or pipelines/."
        ),
    )
    content: str = Field(
        min_length=1,
        description=(
            "Exact text of the file you wrote: a SKILL.md starting with a '---' "
            "frontmatter that has name and description, or a complete pipeline.yaml "
            "that validates against the registry. It is stored verbatim and written "
            "unchanged after a human approves it."
        ),
    )


class PromoteTools:
    """The promote tool bound to one session's corpus and deployment roots."""

    def __init__(
        self,
        *,
        store: AtlasStore,
        session_id: str,
        registry: PromotionRegistry,
        root: Mapping[str, str | Path] | str | Path,
    ) -> None:
        self._store = store
        self._session_id = session_id
        # Targets are plugins: the tool knows only their names, the registry
        # resolves a name to the target that validates the body and places it.
        self._registry = registry
        # One deployment may keep skills and pipelines under different roots:
        # a mapping resolves the root per target name, a single path is the
        # root for every target.
        self._root = root if isinstance(root, Mapping) else Path(root)

    def promote(self, args: Mapping[str, object]) -> ToolResult:
        """Record a pending proposal; the target file waits for a human."""
        target_name = str(args.get("target") or "")
        try:
            # An unregistered target is a refused proposal, never a tool crash.
            target = self._registry.get(target_name)
            root = self._root.get(target_name) if isinstance(self._root, Mapping) else self._root
            if root is None:
                raise PromoteError(f"no root is configured for target {target_name!r}")
            proposal = create_proposal(
                self._store,
                str(args.get("algorithm_id") or ""),
                target=target,
                slug=str(args.get("name") or ""),
                content=str(args.get("content") or ""),
                root=root,
                session_id=self._session_id,
            )
        except PromoteNotFound as exc:
            return ToolResult(ok=False, error_code=UNKNOWN_ALGORITHM, error=str(exc))
        except PromoteError as exc:
            return ToolResult(ok=False, error_code=PROMOTION_REFUSED, error=str(exc))
        except Exception as exc:  # the handler never raises (tool contract)
            # A broken corpus payload or a store failure is a result the model
            # can act on, not a crash out of the tool loop.
            logger.exception("promote: unexpected failure")
            return ToolResult(ok=False, error_code=TOOL_ERROR, error=f"promote: {exc}")
        proposal_data = proposal.as_dict()
        summary = (
            f"promotion proposed: {proposal.slug} -> {proposal.target} (waiting for human approval)"
        )
        endpoint = proposal.payload.get("approval_endpoint")
        output = (
            f"{summary}; approve with POST {endpoint}."
            " The stored body is exactly the text you sent; the algorithm stays"
            " in the corpus either way."
        )
        return ToolResult(
            ok=True,
            output=output,
            summary=summary,
            data={"approval_required": True, "proposal": proposal_data},
        )

    def register(self, registry: ToolRegistry) -> None:
        registry.register(
            ToolSpec(
                name="promote",
                description=(
                    "Propose turning a corpus algorithm into a reusable artifact: a "
                    "skill or a registry pipeline. Write the file body yourself and "
                    "pass its exact text as 'content' -- a SKILL.md with a '---' "
                    "frontmatter naming it, or a complete pipeline.yaml that validates "
                    "against the registry. The tool validates that text, stores it "
                    "with its sha256 and records a proposal (approval_required). A "
                    "human approves it before any file is written, and the approval "
                    "writes exactly the reviewed text; the algorithm stays in the "
                    "corpus either way."
                ),
                effect=ToolEffect.READ,
                args_model=PromoteArgs,
                run=self.promote,
                parallel_safe=False,
            )
        )

"""Machine profiles: how much of this machine a run may use.

The same package runs on a laptop with a few gigabytes free and on a server that
mirrors a corpus; the difference is not a flag per command but a budget. A
profile names that budget in one place, so a laptop run cannot be made to open
sixteen connections by copying a command line from a server run.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

__all__ = ["DEFAULT_PROFILE", "PROFILES", "PROFILE_NAMES", "Profile", "resolve_profile"]

#: One megabyte, so the budgets below read as sizes.
_MB = 1024 * 1024


@dataclass(frozen=True)
class Profile:
    """The budget of one machine class."""

    name: str
    #: Parallel network requests for a bulk import. The corpus keeps one writer,
    #: so this is only about waiting on the network, not about writing faster.
    fetch_workers: int
    #: The largest single supplementary file the machine agrees to keep.
    max_supplement_bytes: int
    #: gzip level for text artifacts: 6 is the usual size/time knee.
    artifact_compresslevel: int


PROFILES: dict[str, Profile] = {
    "laptop": Profile(
        name="laptop",
        fetch_workers=4,
        max_supplement_bytes=50 * _MB,
        artifact_compresslevel=6,
    ),
    "desktop": Profile(
        name="desktop",
        fetch_workers=8,
        max_supplement_bytes=200 * _MB,
        artifact_compresslevel=6,
    ),
    "server": Profile(
        name="server",
        fetch_workers=16,
        max_supplement_bytes=1024 * _MB,
        artifact_compresslevel=6,
    ),
}

DEFAULT_PROFILE = "laptop"

#: Every profile name, for a CLI choice list.
PROFILE_NAMES = tuple(PROFILES)


def resolve_profile(name: str | None = None) -> Profile:
    """The named profile, the environment's, or the laptop one.

    An unknown name is an error: silently falling back to laptop limits on a
    server would make a long run mysteriously slow, and silently using server
    limits on a laptop would fill a disk.
    """
    chosen = name or os.environ.get("LISE_PROFILE") or DEFAULT_PROFILE
    profile = PROFILES.get(chosen.strip().lower())
    if profile is None:
        raise ValueError(f"unknown profile {chosen!r}; choose one of {', '.join(PROFILE_NAMES)}")
    return profile

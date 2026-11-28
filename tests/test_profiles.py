"""Machine profiles: one budget per machine class."""

from __future__ import annotations

import pytest

from lise.profiles import DEFAULT_PROFILE, PROFILE_NAMES, PROFILES, resolve_profile


def test_default_profile_is_the_laptop() -> None:
    assert DEFAULT_PROFILE == "laptop"
    assert resolve_profile().name == "laptop"
    assert resolve_profile(None).name == "laptop"


def test_named_profile_is_returned() -> None:
    server = resolve_profile("server")

    assert server.name == "server"
    assert server.fetch_workers == 16
    assert server.max_supplement_bytes > PROFILES["laptop"].max_supplement_bytes


def test_environment_selects_the_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LISE_PROFILE", "desktop")

    assert resolve_profile().name == "desktop"


def test_explicit_name_wins_over_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LISE_PROFILE", "desktop")

    assert resolve_profile("server").name == "server"


def test_unknown_profile_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown profile"):
        resolve_profile("supercomputer")


def test_every_profile_has_a_positive_budget() -> None:
    for name in PROFILE_NAMES:
        profile = PROFILES[name]
        assert profile.fetch_workers >= 1
        assert profile.max_supplement_bytes > 0
        assert 0 <= profile.artifact_compresslevel <= 9

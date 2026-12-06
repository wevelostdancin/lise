"""Offline fixtures for the lise-web API tests.

Every test runs against a fresh SqliteKernel and artifact tree. A socket guard
makes any accidental network call an immediate failure.
"""

from __future__ import annotations

import socket
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lise_web.app import create_app
from lise_web.demo import seed_demo_data
from lise_web.services import WebServices


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Zero network calls: the demo corpus and the API are fully local."""

    def blocked(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("network access is forbidden in lise-web tests")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


@pytest.fixture
def demo_services(tmp_path: Path) -> WebServices:
    """Demo services over a freshly seeded corpus."""
    return seed_demo_data(tmp_path / "work")


@pytest.fixture
def services(demo_services: WebServices) -> WebServices:
    """The same corpus with the demo flag off and no build to serve.

    Tests must not pass or fail because a developer happened to run
    `npm run build` in this checkout; the SPA fallback has its own fixture.
    """
    return replace(demo_services, demo=False, frontend_dist=None, model_name="")


@pytest.fixture
def demo_client(demo_services: WebServices) -> Any:
    # The context manager keeps one portal alive so background run tasks are
    # not cancelled when an individual request finishes.
    with TestClient(create_app(demo_services)) as test_client:
        yield test_client


@pytest.fixture
def client(services: WebServices) -> Any:
    with TestClient(create_app(services)) as test_client:
        yield test_client

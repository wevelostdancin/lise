"""All five settings/setup endpoints: loopback only, no key material."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lise.config import Config
from lise_web.app import create_app
from lise_web.services import WebServices
from lise_web.settings import SettingsStore

_ENV_KEY = "LISE_TEST_KEY_ENV"
_KEY = "FAKE-KEY-DO-NOT-USE"
_RUNTIME_KEY = "ANOTHER-FAKE-KEY"


@pytest.fixture
def configured(
    services: WebServices, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, SettingsStore]:
    monkeypatch.setenv(_ENV_KEY, _KEY)
    store = SettingsStore(
        config=Config(
            model="",
            base_url="https://example.test/v1",
            api_key_env=_ENV_KEY,
            data_dir=tmp_path / "data",
        ),
        path=tmp_path / "cfg/lise/config.toml",
    )
    return TestClient(create_app(services, settings=store), client=("127.0.0.1", 1234)), store


def test_get_settings_never_returns_a_key(configured: tuple[TestClient, SettingsStore]) -> None:
    client, _ = configured
    response = client.get("/api/settings")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["key_configured"] is True
    assert body["model"] == ""
    assert body["lang"] == "ru"
    assert body["api_key_env"] == _ENV_KEY
    assert _KEY not in json.dumps(body)


def test_put_settings_persists_without_the_key(
    configured: tuple[TestClient, SettingsStore],
) -> None:
    client, store = configured
    response = client.put(
        "/api/settings",
        json={
            "model": "provider/model",
            "base_url": "https://provider.test/v1",
            "lang": "en",
            "data_dir": str(store.config.data_dir),
            "api_key": _RUNTIME_KEY,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == client.get("/api/settings").json()
    assert _RUNTIME_KEY not in json.dumps(body)
    assert _RUNTIME_KEY not in store.path.read_text(encoding="utf-8")
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert store._runtime_key == _RUNTIME_KEY


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ({"lang": "fr"}, "lang must be"),
        ({"base_url": "file:///tmp/model"}, "base_url must be"),
        ({"data_dir": "relative"}, "absolute path"),
        ({"unexpected": "x"}, "unknown setting"),
    ],
)
def test_put_settings_rejects_bad_values(
    configured: tuple[TestClient, SettingsStore], patch: dict[str, Any], message: str
) -> None:
    client, _ = configured
    response = client.put("/api/settings", json=patch)
    assert response.status_code == 422, response.text
    assert message in response.text


def test_settings_test_reports_missing_model_and_key(
    configured: tuple[TestClient, SettingsStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = configured
    first = client.post("/api/settings/test")
    assert first.status_code == 200
    assert first.json()["error"] == "model not configured"
    assert first.json()["ok"] is False

    assert client.put("/api/settings", json={"model": "provider/model"}).status_code == 200
    monkeypatch.delenv(_ENV_KEY, raising=False)
    second = client.post("/api/settings/test").json()
    assert second["error"] == "api key not configured"
    assert second["ok"] is False


def test_settings_test_uses_write_only_key_and_sanitizes_errors(
    configured: tuple[TestClient, SettingsStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, store = configured
    seen: list[str] = []

    def checker(model: str, base_url: str, api_key: str) -> tuple[bool, str | None]:
        seen.append(api_key)
        return False, "provider echoed " + api_key

    store.checker = checker
    assert client.put("/api/settings", json={"model": "provider/model"}).status_code == 200
    monkeypatch.delenv(_ENV_KEY, raising=False)
    assert client.put("/api/settings", json={"api_key": _RUNTIME_KEY}).status_code == 200
    report = client.post("/api/settings/test")
    assert report.status_code == 200
    body = report.json()
    assert body["ok"] is False
    assert body["model"] == "provider/model"
    assert isinstance(body["latency_ms"], int)
    assert _RUNTIME_KEY not in json.dumps(body)
    assert seen == [_RUNTIME_KEY]


def test_setup_status_tracks_file_model_and_papers(
    configured: tuple[TestClient, SettingsStore],
) -> None:
    client, _ = configured
    first = client.get("/api/setup/status").json()
    assert first["needs_setup"] is True
    assert first["model_configured"] is False
    assert first["key_configured"] is True
    assert first["papers"] >= 1
    assert first["lang"] == "ru"
    assert first["version"]

    assert client.put("/api/settings", json={"model": "provider/model"}).status_code == 200
    second = client.get("/api/setup/status").json()
    assert second["needs_setup"] is False
    assert second["model_configured"] is True


def test_setup_import_rejects_bad_paths_and_bad_packs(
    configured: tuple[TestClient, SettingsStore], tmp_path: Path
) -> None:
    client, _ = configured
    assert client.post("/api/setup/import", json={"path": "relative.pack"}).status_code == 422
    assert (
        client.post("/api/setup/import", json={"path": str(tmp_path / "missing.pack")}).status_code
        == 422
    )
    bad = tmp_path / "bad.pack"
    bad.write_bytes(b"not a tar")
    response = client.post("/api/setup/import", json={"path": str(bad)})
    assert response.status_code == 422, response.text
    assert "not a readable knowledge pack" in response.text


def test_every_settings_endpoint_refuses_non_loopback_clients(
    services: WebServices, tmp_path: Path
) -> None:
    store = SettingsStore(
        config=Config(api_key_env=_ENV_KEY, data_dir=tmp_path / "data"),
        path=tmp_path / "cfg/lise/config.toml",
    )
    with TestClient(create_app(services, settings=store), client=("192.0.2.10", 1234)) as client:
        assert client.get("/api/settings").status_code == 403
        assert client.put("/api/settings", json={"lang": "en"}).status_code == 403
        assert client.post("/api/settings/test").status_code == 403
        assert client.get("/api/setup/status").status_code == 403
        assert (
            client.post(
                "/api/setup/import", json={"path": str(tmp_path / "missing.pack")}
            ).status_code
            == 403
        )

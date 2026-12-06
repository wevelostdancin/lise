"""Settings store and serve --data-dir: local config, no key material."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lise.config import Config, default_config_path
from lise.models import ValidationError
from lise_web import settings as settings_api
from lise_web.app import create_app
from lise_web.serve import _resolve_paths, build_parser, build_services

_FAKE_KEY = "FAKE-KEY-DO-NOT-USE"
_ENV_KEYS = (
    "LISE_LLM_MODEL",
    "LISE_MODEL",
    "LISE_LLM_BASE_URL",
    "LISE_BASE_URL",
    "LISE_LLM_API_KEY_ENV",
    "LISE_API_KEY_ENV",
    "LISE_DATA_DIR",
    "LISE_LANG",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (*_ENV_KEYS, "XDG_CONFIG_HOME", "LISE_FRONTEND_DIST"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def store(tmp_path: Path) -> settings_api.SettingsStore:
    cfg = Config(
        model="",
        base_url="https://example.test/v1",
        api_key_env="LISE_TEST_KEY_ENV",  # pragma: allowlist secret
        data_dir=tmp_path / "data",
        lang="ru",
    )
    return settings_api.SettingsStore(config=cfg, path=tmp_path / "cfg/lise/config.toml")


def test_snapshot_reports_only_key_presence(
    store: settings_api.SettingsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LISE_TEST_KEY_ENV", raising=False)
    body = store.snapshot()
    assert body["key_configured"] is False
    monkeypatch.setenv("LISE_TEST_KEY_ENV", _FAKE_KEY)
    body = store.snapshot()
    assert body["key_configured"] is True
    assert _FAKE_KEY not in json.dumps(body)
    assert set(body) == {
        "model",
        "base_url",
        "api_key_env",
        "key_configured",
        "lang",
        "data_dir",
        "config_path",
        "version",
    }


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ({"lang": "fr"}, "lang must be"),
        ({"base_url": "ftp://example.test"}, "base_url must be"),
        ({"data_dir": "relative/path"}, "absolute path"),
        ({"bogus": "x"}, "unknown setting"),
        ({"model": 7}, "must be a string"),
        ([], "body must be a JSON object"),
    ],
)
def test_patch_validation(store: settings_api.SettingsStore, patch: Any, message: str) -> None:
    with pytest.raises(ValidationError) as raised:
        store.validate_patch(patch)
    assert message in str(raised.value)


def test_update_persists_config_but_never_the_key(store: settings_api.SettingsStore) -> None:
    store.update(
        {
            "model": "provider/model",
            "data_dir": str(store.config.data_dir),
            "lang": "en",
            "api_key": _FAKE_KEY,
        }
    )
    text = store.path.read_text(encoding="utf-8")
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert "provider/model" in text
    assert _FAKE_KEY not in text
    assert store._runtime_key == _FAKE_KEY
    assert _FAKE_KEY not in json.dumps(store.snapshot())
    assert store.config.lang == "en"


def test_test_connection_reports_unconfigured_model(store: settings_api.SettingsStore) -> None:
    assert store.test_connection() == {
        "ok": False,
        "model": "",
        "latency_ms": 0,
        "error": "model not configured",
    }
    store.update({"model": "provider/model"})
    assert store.test_connection()["error"] == "api key not configured"


def test_test_connection_uses_runtime_key_and_redacts_errors(
    store: settings_api.SettingsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    def checker(model: str, base_url: str, api_key: str) -> tuple[bool, str | None]:
        seen.update(model=model, base_url=base_url, api_key=api_key)
        return False, "upstream said " + api_key

    store.checker = checker
    store.update({"model": "provider/model", "api_key": _FAKE_KEY})
    report = store.test_connection()
    assert seen == {
        "model": "provider/model",
        "base_url": "https://example.test/v1",
        "api_key": _FAKE_KEY,
    }
    assert report["ok"] is False
    assert report["model"] == "provider/model"
    assert isinstance(report["latency_ms"], int)
    assert _FAKE_KEY not in report["error"]
    assert "[redacted]" in report["error"]


def test_serve_parser_derives_paths_from_data_dir(tmp_path: Path) -> None:
    data = tmp_path / "root"
    data.mkdir()
    (data / "lake.db").write_bytes(b"")
    (data / "ontology.db").write_bytes(b"")

    args = build_parser().parse_args(
        ["--data-dir", str(data), "--host", "127.0.0.1", "--port", "8765"]
    )
    assert args.data_dir == data
    paths = _resolve_paths(args, data, derive_optional=True)
    assert paths.db == data / "corpus.db"
    assert paths.artifacts == data / "artifacts"
    assert paths.lake == data / "lake.db"
    assert paths.ontology == data / "ontology.db"
    assert paths.llm_cache is None

    (data / "llm-cache.db").write_bytes(b"")
    assert _resolve_paths(args, data, derive_optional=True).llm_cache == data / "llm-cache.db"

    explicit = build_parser().parse_args(
        ["--data-dir", str(data), "--db", str(tmp_path / "other.db")]
    )
    assert (
        _resolve_paths(explicit, explicit.data_dir, derive_optional=True).db
        == tmp_path / "other.db"
    )


def test_serve_data_dir_creates_corpus_and_serves_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    data = tmp_path / "root"
    data.mkdir()
    args = build_parser().parse_args(["--data-dir", str(data), "--port", "8765"])
    app = build_services(args)
    try:
        assert (data / "corpus.db").is_file()
        assert (data / "artifacts").is_dir()
        with TestClient(
            create_app(app.services, settings=app.settings), client=("127.0.0.1", 1234)
        ) as client:
            health = client.get("/api/health")
            assert health.status_code == 200, health.text
            assert health.json()["status"] == "ok"
            settings = client.get("/api/settings").json()
            assert settings["config_path"] == str(default_config_path())
            assert settings["data_dir"] == str(data)
    finally:
        app.close()


def test_serve_legacy_db_artifacts_do_not_attach_derived_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    data = tmp_path / "legacy"
    data.mkdir()
    for name in ("lake.db", "ontology.db", "llm-cache.db"):
        (data / name).write_bytes(b"")

    args = build_parser().parse_args(
        ["--db", str(data / "corpus.db"), "--artifacts", str(data / "artifacts")]
    )
    app = build_services(args)
    try:
        assert app.paths is not None
        assert app.paths.lake is None
        assert app.paths.ontology is None
        assert app.paths.llm_cache is None
        assert app.services.lake_available is False
        assert app.services.grounder is None
    finally:
        app.close()


def test_serve_without_a_data_source_exits_two_with_a_clear_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "empty-cfg"))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    args = build_parser().parse_args([])
    with pytest.raises(ValidationError, match="needs --data-dir"):
        build_services(args)

    from lise_web import serve

    assert serve.main([]) == 2
    assert "needs --data-dir" in capsys.readouterr().err

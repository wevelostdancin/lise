"""Config file: defaults, strict validation, permissions and priority."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from lise import config
from lise import llm as llm_module
from lise.llm import DEFAULT_BASE_URL
from lise.models import ValidationError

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
    for key in (*_ENV_KEYS, "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        monkeypatch.delenv(key, raising=False)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults_follow_xdg_directories(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert config.load_config(tmp_path / "missing.toml") == config.Config()
    assert config.default_config_path() == Path.home() / ".config/lise/config.toml"
    assert config.default_data_dir() == Path.home() / ".local/share/lise"

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert config.default_config_path() == tmp_path / "cfg/lise/config.toml"
    assert config.default_data_dir() == tmp_path / "data/lise"


def test_save_is_a_strict_roundtrip_with_secure_modes(tmp_path: Path) -> None:
    target = tmp_path / "lise" / "config.toml"
    cfg = config.Config(
        model="provider/model",
        base_url="https://example.test/v1",
        api_key_env="FIXED_KEY_ENV",  # pragma: allowlist secret
        data_dir=tmp_path / "data",
        lang="en",
    )
    assert config.save_config(cfg, target) == target
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert config.load_config(target) == cfg

    text = target.read_text(encoding="utf-8")
    assert "[model]" in text and "[data]" in text and "[ui]" in text
    assert "FIXED_KEY_ENV" in text
    assert "sk-" not in text


def test_save_replaces_atomically_without_leaving_a_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "lise" / "config.toml"
    calls: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def tracking_replace(source: Any, destination: Any) -> None:
        src, dst = Path(source), Path(destination)
        assert src.parent == dst.parent
        calls.append((src, dst))
        real_replace(src, dst)

    monkeypatch.setattr(config.os, "replace", tracking_replace)
    config.save_config(config.Config(model="first"), target)
    config.save_config(config.Config(model="second"), target)

    assert len(calls) == 2
    assert all(source.name.startswith(".config-") for source, _ in calls)
    assert list(target.parent.glob(".config-*.tmp")) == []
    assert config.load_config(target).model == "second"


def test_failed_replace_keeps_the_previous_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "lise" / "config.toml"
    config.save_config(config.Config(model="old"), target)

    def failing_replace(*_args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(config.os, "replace", failing_replace)
    with pytest.raises(OSError, match="disk full"):
        config.save_config(config.Config(model="new"), target)
    assert config.load_config(target).model == "old"
    assert list(target.parent.glob(".config-*.tmp")) == []


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[model]\nbad_key = "x"\n', "[model].bad_key"),
        ('[bogus]\nmodel = "x"\n', "[bogus]"),
        ('model = "x"\n', "model"),
        ("[model]\nmodel = 7\n", "must be a string"),
        ('[ui]\nlang = "fr"\n', "lang must be"),
        ('[model]\nbase_url = "ftp://example.test"\n', "base_url must be"),
        ("[data]\nnot a table", "invalid config"),
    ],
)
def test_unknown_or_invalid_values_are_rejected(tmp_path: Path, text: str, message: str) -> None:
    path = _write(tmp_path / "config.toml", text)
    with pytest.raises(ValidationError) as raised:
        config.load_config(path)
    assert message in str(raised.value)


def test_file_is_the_lowest_nondefault_layer(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "config.toml",
        '[model]\nmodel = "file/model"\nbase_url = "https://file.test/v1"\n'
        'api_key_env = "FILE_KEY"\n[data]\ndir = "/tmp/from-file"\n[ui]\nlang = "en"\n',  # pragma: allowlist secret
    )
    cfg = config.load_config(path)
    assert cfg.model == "file/model"
    assert cfg.base_url == "https://file.test/v1"
    assert cfg.api_key_env == "FILE_KEY"  # pragma: allowlist secret
    assert cfg.data_dir == Path("/tmp/from-file")
    assert cfg.lang == "en"


def test_environment_overrides_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write(tmp_path / "config.toml", '[model]\nmodel = "file/model"\n[ui]\nlang = "en"\n')
    monkeypatch.setenv("LISE_LLM_MODEL", "env/model")
    monkeypatch.setenv("LISE_LANG", "ru")
    monkeypatch.setenv("LISE_DATA_DIR", str(tmp_path / "env-data"))
    cfg = config.resolve_config({}, path)
    assert cfg.model == "env/model"
    assert cfg.lang == "ru"
    assert cfg.data_dir == tmp_path / "env-data"
    assert cfg.base_url == DEFAULT_BASE_URL


def test_environment_overrides_each_named_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key, value in (
        ("LISE_LLM_MODEL", "env/model"),
        ("LISE_LLM_BASE_URL", "https://env.test/v1"),
        ("LISE_LLM_API_KEY_ENV", "ENV_KEY"),
        ("LISE_DATA_DIR", str(tmp_path / "env")),
        ("LISE_LANG", "en"),
    ):
        monkeypatch.setenv(key, value)
    cfg = config.resolve_config(None, tmp_path / "missing.toml")
    assert cfg.model == "env/model"
    assert cfg.base_url == "https://env.test/v1"
    assert cfg.api_key_env == "ENV_KEY"  # pragma: allowlist secret
    assert cfg.data_dir == tmp_path / "env"
    assert cfg.lang == "en"


def test_cli_overrides_environment_and_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path / "config.toml", '[model]\nmodel = "file/model"\n[ui]\nlang = "en"\n')
    monkeypatch.setenv("LISE_LLM_MODEL", "env/model")
    monkeypatch.setenv("LISE_LLM_BASE_URL", "https://env.test/v1")
    monkeypatch.setenv("LISE_LANG", "ru")
    cfg = config.resolve_config(
        {
            "model": "cli/model",
            "base_url": "https://cli.test/v1",
            "api_key_env": "CLI_KEY",  # pragma: allowlist secret
            "data_dir": tmp_path / "cli-data",
            "lang": "en",
            "unused": object(),
        },
        path,
    )
    assert cfg.model == "cli/model"
    assert cfg.base_url == "https://cli.test/v1"
    assert cfg.api_key_env == "CLI_KEY"  # pragma: allowlist secret
    assert cfg.data_dir == tmp_path / "cli-data"
    assert cfg.lang == "en"


def test_empty_cli_flags_do_not_clear_the_file(tmp_path: Path) -> None:
    path = _write(tmp_path / "config.toml", '[model]\nmodel = "file/model"\n')
    cfg = config.resolve_config({"model": None, "lang": None}, path)
    assert cfg.model == "file/model"
    assert cfg.lang == "ru"


def test_legacy_env_aliases_apply_only_when_canonical_names_are_absent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LISE_MODEL", "alias/model")
    monkeypatch.setenv("LISE_BASE_URL", "https://alias.test/v1")
    cfg = config.resolve_config(None, tmp_path / "missing.toml")
    assert cfg.model == "alias/model"
    assert cfg.base_url == "https://alias.test/v1"

    monkeypatch.setenv("LISE_LLM_MODEL", "canonical/model")
    monkeypatch.setenv("LISE_LLM_BASE_URL", "https://canonical.test/v1")
    cfg = config.resolve_config(None, tmp_path / "missing.toml")
    assert cfg.model == "canonical/model"
    assert cfg.base_url == "https://canonical.test/v1"


def test_resaving_an_insecure_config_restores_mode_0600(tmp_path: Path) -> None:
    target = tmp_path / "lise" / "config.toml"
    config.save_config(config.Config(model="first"), target)
    target.chmod(0o666)
    config.save_config(config.Config(model="second"), target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_cheap_model_check_is_one_low_budget_call_with_a_ten_second_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_post(
        self: Any, url: str, *, headers: dict[str, str], body: bytes, timeout: float
    ) -> tuple[int, Any, bytes]:
        seen.update(url=url, headers=headers, body=json.loads(body), timeout=timeout)
        return 200, {}, b"{}"

    monkeypatch.setattr(llm_module.UrllibTransport, "post", fake_post)
    assert llm_module.cheap_model_check("m", "https://example.test/v1/", "FAKE-KEY-DO-NOT-USE") == (
        True,
        None,
    )
    assert seen["url"] == "https://example.test/v1/chat/completions"
    assert seen["body"]["max_tokens"] == 1
    assert seen["timeout"] == 10.0


def test_cheap_model_check_redacts_a_key_from_transport_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_post(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("FAKE-KEY-DO-NOT-USE was rejected")

    monkeypatch.setattr(llm_module.UrllibTransport, "post", failing_post)
    ok, error = llm_module.cheap_model_check("m", "https://example.test/v1", "FAKE-KEY-DO-NOT-USE")
    assert ok is False
    assert "FAKE-KEY-DO-NOT-USE" not in str(error)
    assert "[redacted]" in str(error)

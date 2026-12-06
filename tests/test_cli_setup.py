"""lise setup: a non-interactive, idempotent local bootstrap."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lise import cli
from lise.artifacts import FileArtifactStore
from lise.kernel import SqliteKernel
from lise.models import Paper
from lise.packs import export_pack
from lise.service import attach_paper
from lise.store import SqliteCorpusStore

_FAKE_KEY = "FAKE-KEY-DO-NOT-USE"


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg-home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data-home"))
    monkeypatch.setenv("LISE_LLM_API_KEY", _FAKE_KEY)
    for key in (
        "LISE_LLM_MODEL",
        "LISE_MODEL",
        "LISE_LLM_BASE_URL",
        "LISE_BASE_URL",
        "LISE_LLM_API_KEY_ENV",
        "LISE_API_KEY_ENV",
        "LISE_DATA_DIR",
        "LISE_LANG",
    ):
        monkeypatch.delenv(key, raising=False)


def test_setup_creates_dirs_db_and_config_with_secure_modes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "local-data"
    assert cli.main(["setup", "--data-dir", str(data), "--json"]) == 0
    out = capsys.readouterr().out
    report = json.loads(out)

    assert stat.S_IMODE(data.stat().st_mode) == 0o700
    assert stat.S_IMODE((data / "artifacts").stat().st_mode) == 0o700
    assert (data / "corpus.db").is_file()
    config_path = Path(report["config"])
    assert config_path == tmp_path / "cfg-home/lise/config.toml"
    assert stat.S_IMODE(config_path.stat().st_mode) == 0o600
    assert _FAKE_KEY not in out
    assert _FAKE_KEY not in config_path.read_text(encoding="utf-8")
    assert report["url"] == "http://127.0.0.1:8765"
    assert report["next_step"]
    assert report["lang"] == "ru"
    assert report["model_check"] == "skipped"
    assert report["api_key_env"] == "LISE_LLM_API_KEY"  # pragma: allowlist secret

    # Running again changes nothing and stays quiet about the key.
    assert cli.main(["setup", "--data-dir", str(data), "--json"]) == 0
    second = json.loads(capsys.readouterr().out)
    assert second == report


def test_setup_cli_flags_win_over_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LISE_MODEL", "env/model")
    monkeypatch.setenv("LISE_LANG", "ru")
    assert (
        cli.main(
            [
                "setup",
                "--data-dir",
                str(tmp_path / "data"),
                "--model",
                "cli/model",
                "--base-url",
                "https://cli.test/v1",
                "--api-key-env",
                "CLI_KEY_ENV",
                "--lang",
                "en",
                "--json",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["model"] == "cli/model"
    assert report["base_url"] == "https://cli.test/v1"
    assert report["api_key_env"] == "CLI_KEY_ENV"  # pragma: allowlist secret
    assert report["lang"] == "en"


def test_setup_model_check_is_one_cheap_call_and_never_echoes_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, Any] = {}

    def fake_check(model: str, base_url: str, api_key: str = "") -> tuple[bool, str | None]:
        seen.update(model=model, base_url=base_url, api_key=api_key)
        return True, None

    monkeypatch.setattr(cli, "cheap_model_check", fake_check)
    assert (
        cli.main(
            [
                "setup",
                "--data-dir",
                str(tmp_path / "data"),
                "--model",
                "fake/model",
                "--check-model",
                "--json",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert json.loads(out)["model_check"] == "ok"
    assert seen == {
        "model": "fake/model",
        "base_url": "https://api.openai.com/v1",
        "api_key": _FAKE_KEY,
    }
    assert _FAKE_KEY not in out


def test_failed_model_check_exits_two_without_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing_check(*_args: Any, **_kwargs: Any) -> tuple[bool, str | None]:
        return False, "HTTP 401"

    monkeypatch.setattr(cli, "cheap_model_check", failing_check)
    code = cli.main(
        [
            "setup",
            "--data-dir",
            str(tmp_path / "data"),
            "--model",
            "fake/model",
            "--check-model",
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "HTTP 401" in captured.err
    assert _FAKE_KEY not in captured.out + captured.err
    assert "bad key" not in captured.err


def test_setup_no_check_model_never_calls_the_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("no network call expected")

    monkeypatch.setattr(cli, "cheap_model_check", forbidden)
    assert cli.main(["setup", "--data-dir", str(tmp_path / "data")]) == 0
    assert "model check: skipped" in capsys.readouterr().out


def test_setup_imports_a_pack_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[Any] = []

    def fake_import(store: Any, path: Path, *, artifact_store: Any) -> SimpleNamespace:
        calls.append((path, artifact_store))
        return SimpleNamespace(imported={"paper": 2, "claim": 3})

    monkeypatch.setattr(cli, "import_pack", fake_import)
    pack = tmp_path / "starter.lise-pack.tar.gz"
    pack.write_bytes(b"not a real pack")
    assert (
        cli.main(["setup", "--data-dir", str(tmp_path / "data"), "--pack", str(pack), "--json"])
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["imported"] == {"paper": 2, "claim": 3}
    assert len(calls) == 1
    assert calls[0][0] == pack


def test_setup_imports_a_real_pack(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    seed_db = tmp_path / "seed.db"
    artifacts = FileArtifactStore(tmp_path / "seed-artifacts")
    with SqliteKernel(seed_db) as kernel:
        attach_paper(
            kernel,
            Paper(
                title="An open access paper",
                authors=("A",),
                year=2020,
                doi="10.1000/pack-fixture",
                license="cc-by",
                allowed_use="open",
            ),
            session_id="seed",
            artifact_store=artifacts,
            artifact_text="An open access paper with reproducible results.",
        )
    pack = tmp_path / "starter.lise-pack.tar.gz"
    with SqliteKernel(seed_db) as kernel:
        export_pack(kernel, pack, session_id="seed", artifact_store=artifacts)

    data = tmp_path / "data"
    assert cli.main(["setup", "--data-dir", str(data), "--pack", str(pack), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["imported"].get("paper", 0) >= 1
    with SqliteKernel(data / "corpus.db") as kernel:
        assert SqliteCorpusStore(kernel).count(kind="paper") >= 1

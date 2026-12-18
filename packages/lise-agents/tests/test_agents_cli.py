"""CLI surface: help, argument errors, replay failure and MCP delegation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lise_agents import cli


def test_no_command_prints_help_and_returns_2(capsys: Any) -> None:
    assert cli.main([]) == 2
    out = capsys.readouterr().out
    assert "run" in out and "replay" in out and "mcp" in out


def test_run_requires_model_and_question(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as missing_model:
        cli.main(
            [
                "run",
                "--db",
                str(tmp_path / "db.sqlite"),
                "--artifacts",
                str(tmp_path / "a"),
                "--question",
                "q",
            ]
        )
    assert missing_model.value.code == 2
    with pytest.raises(SystemExit) as missing_question:
        cli.main(
            [
                "run",
                "--db",
                str(tmp_path / "db.sqlite"),
                "--artifacts",
                str(tmp_path / "a"),
                "--model",
                "m",
            ]
        )
    assert missing_question.value.code == 2


def test_run_rejects_invalid_budget_and_empty_question(tmp_path: Path, capsys: Any) -> None:
    base = [
        "run",
        "--db",
        str(tmp_path / "db.sqlite"),
        "--artifacts",
        str(tmp_path / "a"),
        "--question",
        "q",
        "--model",
        "m",
    ]
    assert cli.main([*base, "--max-turns", "0"]) == 1
    assert "max_turns" in capsys.readouterr().err
    empty = [*base]
    empty[empty.index("q")] = "   "
    assert cli.main(empty) == 1
    assert "question" in capsys.readouterr().err


def test_replay_missing_run_returns_1(tmp_path: Path, capsys: Any) -> None:
    code = cli.main(
        [
            "replay",
            "--db",
            str(tmp_path / "db.sqlite"),
            "--artifacts",
            str(tmp_path / "a"),
            "--run-id",
            "missing",
            "--json",
        ]
    )
    assert code == 1
    import json

    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert out["errors"]


def test_mcp_subcommand_delegates(monkeypatch: Any) -> None:
    seen: list[list[str]] = []

    def fake_mcp(argv: list[str]) -> int:
        seen.append(list(argv))
        return 0

    monkeypatch.setattr(cli, "mcp_main", fake_mcp)
    assert cli.main(["mcp", "--db", "db.sqlite", "--artifacts", "a"]) == 0
    assert seen == [["--db", "db.sqlite", "--artifacts", "a"]]

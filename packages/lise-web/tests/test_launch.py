"""Offline tests for the background launcher state machine.

No test starts a server, sleeps for real, or opens a socket: health probes,
process spawning, the clock, sleep and ps are injected or patched.
"""

from __future__ import annotations

import errno
import signal
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from lise_web import cli, launch, serve
from lise_web.launch import DataPaths, LaunchError, ServerInfo

OUR_COMMAND = "/opt/venv/bin/python -m lise_web serve --data-dir /tmp/lise"
FOREIGN_COMMAND = "/opt/venv/bin/python -m another_service --port 8765"


def _write_pid(paths: DataPaths, pid: int) -> None:
    paths.ensure()
    paths.pid.write_text(f"{pid}\n", encoding="utf-8")


class FakeClock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class FakeProcess:
    def __init__(self, pid: int = 4242, exit_code: int | None = None) -> None:
        self.pid = pid
        self.exit_code = exit_code
        self.killed = False
        self.argv: list[str] = []

    def poll(self) -> int | None:
        return self.exit_code

    def kill(self) -> None:
        self.killed = True
        self.exit_code = -9


class FakeSignals:
    """A stand-in for os.kill: signal 0 probes, TERM/KILL reap by default."""

    def __init__(
        self, alive: Sequence[int] = (), *, stubborn: bool = False, unkillable: bool = False
    ) -> None:
        self.alive: set[int] = set(alive)
        self.stubborn = stubborn
        self.unkillable = unkillable
        self.calls: list[tuple[int, int]] = []

    def kill(self, pid: int, sig: int) -> None:
        self.calls.append((pid, sig))
        if sig == 0:
            if pid not in self.alive:
                raise ProcessLookupError(errno.ESRCH, "no such process")
            return
        if sig == signal.SIGTERM and not self.stubborn:
            self.alive.discard(pid)
        if sig == signal.SIGKILL and not self.unkillable:
            self.alive.discard(pid)

    def sent(self, sig: int) -> list[int]:
        return [pid for pid, signal_number in self.calls if signal_number == sig]


@pytest.fixture
def signals(monkeypatch: pytest.MonkeyPatch) -> FakeSignals:
    fake = FakeSignals()
    monkeypatch.setattr(launch.os, "kill", fake.kill)
    return fake


def _spawn_returning(
    process: FakeProcess, *, log_line: str | None = "ready\n"
) -> Callable[[DataPaths, Sequence[str]], FakeProcess]:
    def spawn(paths: DataPaths, argv: Sequence[str]) -> FakeProcess:
        process.argv = list(argv)
        if log_line is not None:
            paths.log.write_text(log_line, encoding="utf-8")
        return process

    return spawn


def _yes(_url: str) -> bool:
    return True


def _no(_url: str) -> bool:
    return False


def test_start_success_records_pid_url_and_private_permissions(tmp_path: Path) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    process = FakeProcess(pid=4242)
    clock = FakeClock()

    info = launch.start_server(
        paths,
        timeout=1.0,
        probe=_yes,
        spawn=_spawn_returning(process),
        sleep=clock.advance,
        clock=clock,
        command=lambda pid: None,
    )

    assert info == ServerInfo(
        pid=4242,
        url="http://127.0.0.1:8765",
        data_dir=paths.root,
        log=paths.log,
    )
    assert paths.pid.read_text(encoding="utf-8") == "4242\n"
    assert paths.root.stat().st_mode & 0o777 == 0o700
    assert paths.artifacts.stat().st_mode & 0o777 == 0o700
    assert paths.pid.stat().st_mode & 0o777 == 0o600
    assert paths.log.stat().st_mode & 0o777 == 0o600
    assert process.argv == [
        "serve",
        "--data-dir",
        str(paths.root),
        "--host",
        "127.0.0.1",
        "--port",
        "8765",
    ]


def test_start_passes_explicit_argv_without_secret_values(tmp_path: Path) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    process = FakeProcess()
    clock = FakeClock()

    launch.start_server(
        paths,
        host="127.0.0.1",
        port=9999,
        model="fake/model",
        base_url="https://example.invalid/v1",
        api_key_env="LISE_LLM_API_KEY",  # pragma: allowlist secret - env var name, not a key
        timeout=1.0,
        probe=_yes,
        spawn=_spawn_returning(process),
        sleep=clock.advance,
        clock=clock,
    )

    assert process.argv == [
        "serve",
        "--data-dir",
        str(paths.root),
        "--host",
        "127.0.0.1",
        "--port",
        "9999",
        "--model",
        "fake/model",
        "--base-url",
        "https://example.invalid/v1",
        "--api-key-env",
        "LISE_LLM_API_KEY",
    ]


def test_spawn_argv_is_accepted_by_the_serve_parser(tmp_path: Path) -> None:
    parser = serve.build_parser()
    actions = {action.dest for action in parser._actions}
    if "data_dir" not in actions:
        pytest.skip("serve --data-dir lands with feat/11c-config")
    root = tmp_path / "data"
    namespace = parser.parse_args(
        [
            "--data-dir",
            str(root),
            "--host",
            "127.0.0.1",
            "--port",
            "8765",
            "--model",
            "fake/model",
            "--base-url",
            "https://example.invalid/v1",
            "--api-key-env",
            "LISE_LLM_API_KEY",  # pragma: allowlist secret
        ]
    )
    assert namespace.data_dir == root
    assert namespace.host == "127.0.0.1"
    assert namespace.port == 8765
    assert namespace.model == "fake/model"
    assert namespace.base_url == "https://example.invalid/v1"
    assert namespace.api_key_env == "LISE_LLM_API_KEY"  # pragma: allowlist secret - env name


def test_spawn_uses_explicit_argv_and_detached_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    paths.ensure()
    recorded: dict[str, Any] = {}

    class DummyPopen:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            recorded["args"] = args[0]
            recorded.update(kwargs)

    monkeypatch.setattr(subprocess, "Popen", DummyPopen)

    launch._spawn(paths, ["serve", "--data-dir", str(paths.root)])

    assert recorded["args"] == [
        sys.executable,
        "-m",
        "lise_web",
        "serve",
        "--data-dir",
        str(paths.root),
    ]
    assert recorded["start_new_session"] is True
    assert "shell" not in recorded
    assert paths.log.stat().st_mode & 0o777 == 0o600


def test_start_refuses_a_healthy_server_already_running(
    tmp_path: Path, signals: FakeSignals
) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 111)
    signals.alive.add(111)
    spawned: list[Sequence[str]] = []

    def spawn(_paths: DataPaths, argv: Sequence[str]) -> FakeProcess:
        spawned.append(argv)
        return FakeProcess()

    with pytest.raises(LaunchError, match="already running"):
        launch.start_server(
            paths,
            probe=_yes,
            spawn=spawn,
            command=lambda pid: OUR_COMMAND if pid == 111 else None,
        )
    assert spawned == []


def test_start_fails_with_log_tail_when_process_exits(tmp_path: Path) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    process = FakeProcess(pid=4242, exit_code=3)
    paths.ensure()
    paths.log.write_text("starting\nTraceback\nValueError: boom\n", encoding="utf-8")

    with pytest.raises(LaunchError) as caught:
        launch.start_server(
            paths,
            timeout=1.0,
            probe=_no,
            spawn=_spawn_returning(process, log_line=None),
            clock=FakeClock(),
        )
    message = str(caught.value)
    assert "3" in message
    assert str(paths.log) in message
    assert "ValueError: boom" in message
    assert not paths.pid.exists()


def test_start_kills_process_group_and_clears_pid_on_health_timeout(
    tmp_path: Path, signals: FakeSignals
) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    process = FakeProcess(pid=4242)
    clock = FakeClock()
    killed_groups: list[int] = []
    _write_pid(paths, 4242)

    with pytest.raises(LaunchError) as caught:
        launch.start_server(
            paths,
            timeout=0.5,
            probe=_no,
            spawn=_spawn_returning(process),
            sleep=clock.advance,
            clock=clock,
            command=lambda pid: None,
            kill=killed_groups.append,
        )
    message = str(caught.value)
    assert "http://127.0.0.1:8765/api/health" in message
    assert str(paths.log) in message
    assert killed_groups == [4242]
    assert process.killed is False
    assert signals.sent(signal.SIGKILL) == []
    assert not paths.pid.exists()


def test_start_falls_back_to_process_kill_when_group_kill_fails(
    tmp_path: Path, signals: FakeSignals
) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    process = FakeProcess()
    clock = FakeClock()

    def fail_kill(_pid: int) -> None:
        raise OSError("no process group")

    with pytest.raises(LaunchError):
        launch.start_server(
            paths,
            timeout=0.5,
            probe=_no,
            spawn=_spawn_returning(process),
            sleep=clock.advance,
            clock=clock,
            command=lambda pid: None,
            kill=fail_kill,
        )
    assert process.killed is True
    assert not paths.pid.exists()


def test_start_replaces_a_stale_pid_without_signalling_it(
    tmp_path: Path, signals: FakeSignals
) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 777)
    queried: list[int] = []

    def command(pid: int) -> str | None:
        queried.append(pid)
        return None

    info = launch.start_server(
        paths,
        probe=_yes,
        spawn=_spawn_returning(FakeProcess()),
        clock=FakeClock(),
        command=command,
    )

    assert info.pid == 4242
    assert paths.pid.read_text(encoding="utf-8") == "4242\n"
    assert signals.sent(signal.SIGTERM) == []
    assert signals.sent(signal.SIGKILL) == []
    assert queried == []  # a dead pid is never queried with ps


def test_start_does_not_kill_a_foreign_process_at_the_pid(
    tmp_path: Path, signals: FakeSignals
) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 777)
    signals.alive.add(777)

    def command(pid: int) -> str | None:
        return FOREIGN_COMMAND if pid == 777 else None

    info = launch.start_server(
        paths,
        probe=_yes,
        spawn=_spawn_returning(FakeProcess()),
        clock=FakeClock(),
        command=command,
    )

    assert info.pid == 4242
    assert paths.pid.read_text(encoding="utf-8").strip() == "4242"
    assert signals.sent(signal.SIGTERM) == []
    assert signals.sent(signal.SIGKILL) == []


def test_concurrent_start_is_rejected(tmp_path: Path) -> None:
    fcntl = pytest.importorskip("fcntl")
    paths = DataPaths.from_root(tmp_path / "data")
    paths.ensure()
    spawned: list[Sequence[str]] = []

    def spawn(_paths: DataPaths, argv: Sequence[str]) -> FakeProcess:
        spawned.append(argv)
        return FakeProcess()

    with paths.lock.open("wb") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(LaunchError, match="already starting"):
            launch.start_server(paths, probe=_yes, spawn=spawn, clock=FakeClock())
    assert spawned == []


def test_stop_without_pid_returns_false(tmp_path: Path, signals: FakeSignals) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    assert launch.stop_server(paths) is False
    assert signals.calls == []


def test_stop_terminates_a_live_process(tmp_path: Path, signals: FakeSignals) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 111)
    signals.alive.add(111)
    clock = FakeClock()

    assert (
        launch.stop_server(
            paths,
            timeout=0.5,
            sleep=clock.advance,
            clock=clock,
            command=lambda pid: OUR_COMMAND,
        )
        is True
    )
    assert signals.sent(signal.SIGTERM) == [111]
    assert signals.sent(signal.SIGKILL) == []
    assert not paths.pid.exists()


def test_stop_escalates_to_sigkill_for_a_stubborn_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSignals(alive=[111], stubborn=True)
    monkeypatch.setattr(launch.os, "kill", fake.kill)
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 111)
    clock = FakeClock()

    assert (
        launch.stop_server(
            paths,
            timeout=0.5,
            sleep=clock.advance,
            clock=clock,
            command=lambda pid: OUR_COMMAND,
        )
        is True
    )
    assert fake.sent(signal.SIGTERM) == [111]
    assert fake.sent(signal.SIGKILL) == [111]
    assert not paths.pid.exists()


def test_stop_does_not_signal_a_foreign_process(tmp_path: Path, signals: FakeSignals) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 111)
    signals.alive.add(111)

    assert launch.stop_server(paths, command=lambda pid: FOREIGN_COMMAND) is False
    assert signals.sent(signal.SIGTERM) == []
    assert signals.sent(signal.SIGKILL) == []
    assert not paths.pid.exists()


def test_stop_uses_health_identity_when_ps_is_unavailable(
    tmp_path: Path, signals: FakeSignals
) -> None:
    """A server that answers /api/health with the recorded pid is ours to stop."""
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 111)
    signals.alive.add(111)
    clock = FakeClock()

    assert (
        launch.stop_server(
            paths,
            timeout=0.5,
            sleep=clock.advance,
            clock=clock,
            command=lambda pid: None,
            identity=111,
        )
        is True
    )
    assert signals.sent(signal.SIGTERM) == [111]
    assert not paths.pid.exists()


def test_stop_without_identity_refuses_when_ps_is_unavailable(
    tmp_path: Path, signals: FakeSignals
) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 111)
    signals.alive.add(111)

    with pytest.raises(LaunchError, match="cannot verify"):
        launch.stop_server(paths, command=lambda pid: None)
    assert signals.sent(signal.SIGTERM) == []
    assert paths.pid.exists()


def test_status_health_identity_marks_running_without_ps(
    tmp_path: Path, signals: FakeSignals
) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 111)
    signals.alive.add(111)

    state = launch.status_of(paths, probe=_yes, command=lambda pid: None, identity=111)
    assert state["running"] is True
    assert state["healthy"] is True

    other = launch.status_of(paths, probe=_yes, command=lambda pid: None, identity=999)
    assert other["running"] == "unknown"
    assert other["healthy"] is False


def test_status_of_reports_stopped_when_no_pid(tmp_path: Path, signals: FakeSignals) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    assert launch.status_of(paths) == {
        "running": False,
        "healthy": False,
        "pid": None,
        "url": "http://127.0.0.1:8765",
        "data_dir": str(paths.root),
        "log": str(paths.log),
    }
    assert signals.calls == []


@pytest.mark.parametrize(
    ("probe", "expected_healthy"),
    [(_yes, True), (_no, False)],
)
def test_status_of_reports_running_and_health(
    tmp_path: Path,
    signals: FakeSignals,
    probe: Callable[[str], bool],
    expected_healthy: bool,
) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 111)
    signals.alive.add(111)

    state = launch.status_of(paths, probe=probe, command=lambda pid: OUR_COMMAND)

    assert state["running"] is True
    assert state["healthy"] is expected_healthy
    assert state["pid"] == 111


def test_status_of_cleans_a_stale_pid(tmp_path: Path, signals: FakeSignals) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 777)

    state = launch.status_of(paths, probe=_yes, command=lambda pid: None)

    assert state["running"] is False
    assert state["healthy"] is False
    assert not paths.pid.exists()


def test_cli_dispatches_start_stop_and_status_with_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, list[str]] = {}

    def fake_start(argv: Sequence[str] | None = None) -> int:
        seen["start"] = list(argv or [])
        return 0

    def fake_stop(argv: Sequence[str] | None = None) -> int:
        seen["stop"] = list(argv or [])
        return 0

    def fake_status(argv: Sequence[str] | None = None) -> int:
        seen["status"] = list(argv or [])
        return 1

    monkeypatch.setattr(launch, "start_command", fake_start)
    monkeypatch.setattr(launch, "stop_command", fake_stop)
    monkeypatch.setattr(launch, "status_command", fake_status)
    data_dir = str(tmp_path / "data")

    assert cli.main(["start", "--data-dir", data_dir]) == 0
    assert cli.main(["stop", "--data-dir", data_dir]) == 0
    assert cli.main(["status", "--data-dir", data_dir]) == 1
    assert seen == {
        "start": ["--data-dir", data_dir],
        "stop": ["--data-dir", data_dir],
        "status": ["--data-dir", data_dir],
    }


def test_cli_usage_lists_every_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--help"]) == 0
    usage = capsys.readouterr().out
    assert "lise-web {demo,serve,start,stop,status}" in usage
    assert cli.main(["unknown"]) == 2


def test_cli_demo_and_serve_dispatch_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    from lise_web import demo

    seen: list[tuple[str, list[str]]] = []

    def fake_demo(argv: Sequence[str] | None = None) -> int:
        seen.append(("demo", list(argv or [])))
        return 0

    def fake_serve(argv: Sequence[str] | None = None) -> int:
        seen.append(("serve", list(argv or [])))
        return 0

    monkeypatch.setattr(demo, "main", fake_demo)
    monkeypatch.setattr(serve, "main", fake_serve)

    assert cli.main(["demo", "--port", "1234"]) == 0
    assert cli.main(["serve", "--db", "x"]) == 0
    assert seen == [("demo", ["demo", "--port", "1234"]), ("serve", ["--db", "x"])]


def test_start_command_returns_one_on_launch_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(*_args: Any, **_kwargs: Any) -> ServerInfo:
        raise LaunchError("server exited with code 3")

    monkeypatch.setattr(launch, "start_server", failing)
    monkeypatch.setattr(launch.webbrowser, "open", lambda _url: pytest.fail("no browser"))

    assert launch.start_command(["--data-dir", str(tmp_path / "data"), "--no-open"]) == 1
    assert "server exited with code 3" in capsys.readouterr().err


def test_stop_command_honours_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[DataPaths] = []

    def fake_stop(paths: DataPaths, **_kwargs: Any) -> bool:
        seen.append(paths)
        return True

    monkeypatch.setattr(launch, "stop_server", fake_stop)

    assert launch.stop_command(["--data-dir", str(tmp_path / "data")]) == 0
    assert seen[0].root == tmp_path / "data"
    assert "stopped" in capsys.readouterr().out


def test_status_command_reports_stopped(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert launch.status_command(["--data-dir", str(tmp_path / "data")]) == 1
    assert "stopped" in capsys.readouterr().out


def test_python_module_status_entry_point(tmp_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "lise_web", "status", "--data-dir", str(tmp_path / "data")],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 1, completed.stderr
    assert "stopped" in completed.stdout


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (OUR_COMMAND, True),
        ("lise-web serve --data-dir /tmp/lise", True),
        ("/opt/venv/bin/python -c 'import lise_web'", False),
        ("uvicorn otherapp:app --app-dir /home/u/lise_web", False),
        ("/opt/venv/bin/python /home/u/lise_web/tools/run.py serve", False),
        ("vim -- -m lise_web serve", False),
        ("python -m lise_web --db serve", False),
        ("", False),
        ("nonsense garbage", False),
        ("/opt/venv/bin/python -m lise_web status", False),
    ],
)
def test_command_matching_uses_exact_tokens(command: str, expected: bool) -> None:
    assert launch._is_our_command(command) is expected


def test_start_refuses_when_command_cannot_be_verified(
    tmp_path: Path, signals: FakeSignals
) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 777)
    signals.alive.add(777)
    spawned: list[Sequence[str]] = []

    def spawn(_paths: DataPaths, argv: Sequence[str]) -> FakeProcess:
        spawned.append(argv)
        return FakeProcess()

    with pytest.raises(LaunchError, match="cannot verify"):
        launch.start_server(paths, probe=_yes, spawn=spawn, command=lambda pid: None)
    assert spawned == []
    assert paths.pid.read_text(encoding="utf-8").strip() == "777"
    assert signals.sent(signal.SIGTERM) == []
    assert signals.sent(signal.SIGKILL) == []


def test_stop_refuses_when_command_cannot_be_verified(tmp_path: Path, signals: FakeSignals) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 777)
    signals.alive.add(777)

    with pytest.raises(LaunchError, match="cannot verify"):
        launch.stop_server(paths, command=lambda pid: None)
    assert signals.sent(signal.SIGTERM) == []
    assert signals.sent(signal.SIGKILL) == []
    assert paths.pid.read_text(encoding="utf-8").strip() == "777"


def test_status_reports_unknown_without_touching_pid(tmp_path: Path, signals: FakeSignals) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 777)
    signals.alive.add(777)

    state = launch.status_of(paths, probe=_yes, command=lambda pid: None)
    assert state["running"] == "unknown"
    assert state["healthy"] is False
    assert state["pid"] == 777
    assert paths.pid.exists()


def test_stop_never_sigkills_when_recheck_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSignals(alive=[111], stubborn=True)
    monkeypatch.setattr(launch.os, "kill", fake.kill)
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 111)
    clock = FakeClock()
    calls = 0

    def command(_pid: int) -> str | None:
        nonlocal calls
        calls += 1
        return OUR_COMMAND if calls == 1 else None

    with pytest.raises(LaunchError, match="cannot re-verify"):
        launch.stop_server(paths, timeout=0.5, sleep=clock.advance, clock=clock, command=command)
    assert fake.sent(signal.SIGTERM) == [111]
    assert fake.sent(signal.SIGKILL) == []
    assert paths.pid.exists()


def test_stop_never_sigkills_a_reused_pid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSignals(alive=[111], stubborn=True)
    monkeypatch.setattr(launch.os, "kill", fake.kill)
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 111)
    clock = FakeClock()
    calls = 0

    def command(_pid: int) -> str | None:
        nonlocal calls
        calls += 1
        return OUR_COMMAND if calls == 1 else FOREIGN_COMMAND

    assert (
        launch.stop_server(paths, timeout=0.5, sleep=clock.advance, clock=clock, command=command)
        is True
    )
    assert fake.sent(signal.SIGTERM) == [111]
    assert fake.sent(signal.SIGKILL) == []
    assert not paths.pid.exists()


def test_stop_reports_failure_when_sigkill_does_not_help(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSignals(alive=[111], stubborn=True, unkillable=True)
    monkeypatch.setattr(launch.os, "kill", fake.kill)
    paths = DataPaths.from_root(tmp_path / "data")
    _write_pid(paths, 111)
    clock = FakeClock()

    with pytest.raises(LaunchError, match="did not exit after SIGKILL"):
        launch.stop_server(
            paths,
            timeout=0.5,
            sleep=clock.advance,
            clock=clock,
            command=lambda pid: OUR_COMMAND,
        )
    assert paths.pid.exists()


def test_pid_is_written_before_health_answers(tmp_path: Path, signals: FakeSignals) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    process = FakeProcess()

    def probe(_url: str) -> bool:
        assert paths.pid.read_text(encoding="utf-8").strip() == "4242"
        return True

    info = launch.start_server(paths, probe=probe, spawn=_spawn_returning(process))
    assert info.pid == 4242
    assert paths.pid.stat().st_mode & 0o777 == 0o600


def test_log_symlink_is_refused_without_touching_target(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    target = tmp_path / "victim.log"
    target.write_text("keep", encoding="utf-8")
    target.chmod(0o644)
    (data / "lise-web.log").symlink_to(target)
    paths = DataPaths.from_root(data)

    with pytest.raises(LaunchError, match="cannot safely open log"):
        launch.start_server(paths, probe=_yes, spawn=_spawn_returning(FakeProcess()))
    assert target.read_text(encoding="utf-8") == "keep"
    assert target.stat().st_mode & 0o777 == 0o644


def test_lock_symlink_is_refused_without_touching_target(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    target = tmp_path / "victim.lock"
    target.write_text("keep", encoding="utf-8")
    target.chmod(0o644)
    (data / "lise-web.lock").symlink_to(target)
    paths = DataPaths.from_root(data)
    paths.ensure()

    with pytest.raises(LaunchError, match="cannot safely open lock"):
        launch.start_server(paths, probe=_yes, spawn=_spawn_returning(FakeProcess()))
    assert target.read_text(encoding="utf-8") == "keep"
    assert target.stat().st_mode & 0o777 == 0o644


def test_existing_data_dir_with_wide_permissions_only_warns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    data.mkdir(mode=0o755)
    data.chmod(0o755)
    paths = DataPaths.from_root(data)
    paths.ensure()
    warning = capsys.readouterr().err
    assert "warning" in warning and "0700" in warning
    assert data.stat().st_mode & 0o777 == 0o755


def test_start_without_fcntl_warns_and_still_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real_import = __import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "fcntl":
            raise ImportError("no fcntl")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fake_import)
    paths = DataPaths.from_root(tmp_path / "data")
    info = launch.start_server(paths, probe=_yes, spawn=_spawn_returning(FakeProcess()))
    assert info.pid == 4242
    assert "fcntl unavailable" in capsys.readouterr().err


def test_base_url_wraps_ipv6_host() -> None:
    assert launch._base_url("::1", 8765) == "http://[::1]:8765"
    assert launch._base_url("0.0.0.0", 8765) == "http://127.0.0.1:8765"


def test_status_command_accepts_host(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        launch.status_command(
            ["--data-dir", str(tmp_path / "data"), "--host", "::1", "--port", "9000"]
        )
        == 1
    )
    assert "stopped" in capsys.readouterr().out


def test_stop_command_returns_one_on_verification_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(*_args: Any, **_kwargs: Any) -> bool:
        raise LaunchError("cannot verify pid 777")

    monkeypatch.setattr(launch, "stop_server", failing)
    assert launch.stop_command(["--data-dir", str(tmp_path / "data")]) == 1
    assert "cannot verify pid 777" in capsys.readouterr().err


def test_start_uses_default_group_kill_on_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    process = FakeProcess()
    clock = FakeClock()
    killpg_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(launch.os, "getpgid", lambda pid: 9001)
    monkeypatch.setattr(launch.os, "killpg", lambda pgid, sig: killpg_calls.append((pgid, sig)))

    with pytest.raises(LaunchError, match="did not answer"):
        launch.start_server(
            paths,
            timeout=0.5,
            probe=_no,
            spawn=_spawn_returning(process),
            sleep=clock.advance,
            clock=clock,
        )
    assert killpg_calls == [(9001, signal.SIGKILL)]
    assert process.killed is False
    assert not paths.pid.exists()


def test_start_falls_back_when_getpgid_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = DataPaths.from_root(tmp_path / "data")
    process = FakeProcess()
    clock = FakeClock()

    def fail_getpgid(_pid: int) -> int:
        raise OSError("no such process group")

    monkeypatch.setattr(launch.os, "getpgid", fail_getpgid)
    monkeypatch.setattr(launch.os, "killpg", lambda *_: pytest.fail("no killpg"))

    with pytest.raises(LaunchError, match="did not answer"):
        launch.start_server(
            paths,
            timeout=0.5,
            probe=_no,
            spawn=_spawn_returning(process),
            sleep=clock.advance,
            clock=clock,
        )
    assert process.killed is True


def test_symlinked_data_dir_is_refused(tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.mkdir()
    link = tmp_path / "data"
    link.symlink_to(victim, target_is_directory=True)
    paths = DataPaths.from_root(link)

    with pytest.raises(LaunchError, match="symlinked data directory"):
        launch.start_server(paths, probe=_yes, spawn=_spawn_returning(FakeProcess()))
    assert list(victim.iterdir()) == []


def test_wide_permission_warning_shows_target_mode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    target = tmp_path / "artifacts-target"
    target.mkdir(mode=0o750)
    target.chmod(0o750)
    (data / "artifacts").symlink_to(target, target_is_directory=True)
    paths = DataPaths.from_root(data)

    paths.ensure()
    warning = capsys.readouterr().err
    assert "0750" in warning
    assert "0777" not in warning

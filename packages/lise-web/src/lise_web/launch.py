"""Easy start, stop and status for the local web service.

A researcher should not have to remember database paths or flags. "lise-web
start" creates the data directory, launches the server in the background, waits
for the health endpoint and opens the browser; "lise-web stop" stops it. The
same directory layout is what the Docker image mounts, so both delivery paths
share one contract:

    <data-dir>/corpus.db          the corpus and every run manifest
    <data-dir>/artifacts/         content-addressed full texts
    <data-dir>/lake.db            optional literature lake for retrieval
    <data-dir>/ontology.db        optional CURIE grounding database
    <data-dir>/llm-cache.db       answer cache
    <data-dir>/lise-web.pid       pid of the background server
    <data-dir>/lise-web.log       its stdout and stderr
    <data-dir>/lise-web.lock      start mutex (never removed)
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import os
import signal
import sys
import tempfile
import time
import webbrowser
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "DataPaths",
    "LaunchError",
    "ServerInfo",
    "command_of",
    "default_data_dir",
    "is_alive",
    "probe_health",
    "start_command",
    "start_server",
    "status_command",
    "status_of",
    "stop_command",
    "stop_server",
]

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
_HEALTH_PATH = "/api/health"


class LaunchError(RuntimeError):
    """Starting or stopping the local server failed, with a readable reason."""


@dataclass(frozen=True)
class DataPaths:
    """Every file one installation owns, derived from a single data directory."""

    root: Path
    db: Path
    artifacts: Path
    lake: Path
    ontology: Path
    llm_cache: Path
    pid: Path
    log: Path
    lock: Path

    @classmethod
    def from_root(cls, root: Path) -> DataPaths:
        base = Path(root).expanduser()
        return cls(
            root=base,
            db=base / "corpus.db",
            artifacts=base / "artifacts",
            lake=base / "lake.db",
            ontology=base / "ontology.db",
            llm_cache=base / "llm-cache.db",
            pid=base / "lise-web.pid",
            log=base / "lise-web.log",
            lock=base / "lise-web.lock",
        )

    @staticmethod
    def _private_dir(path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        # chmod, not just mode=: an inherited umask must not widen the data dir.
        path.chmod(0o700)

    @staticmethod
    def _private_file(path: Path) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)

    def ensure(self) -> None:
        """Create the private layout the server expects; idempotent."""
        self._private_dir(self.root)
        self._private_dir(self.artifacts)
        self._private_file(self.log)

    def optional_lake(self) -> Path | None:
        return self.lake if self.lake.is_file() else None

    def optional_ontology(self) -> Path | None:
        return self.ontology if self.ontology.is_file() else None


@dataclass(frozen=True)
class ServerInfo:
    """What a successful start reports back to the human."""

    pid: int
    url: str
    data_dir: Path
    log: Path


def default_data_dir() -> Path:
    """LISE_DATA_DIR wins, then the XDG data directory."""
    override = os.environ.get("LISE_DATA_DIR")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "share"
    return base / "lise"


def _base_url(host: str, port: int) -> str:
    shown = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    return f"http://{shown}:{port}"


def probe_health(url: str, *, timeout: float = 1.5) -> bool:
    """True when the health endpoint answers 200; never raises."""
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(url + _HEALTH_PATH, timeout=timeout) as response:
            return int(response.status) == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def is_alive(pid: int) -> bool:
    """True when the process exists and can be signalled."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError as exc:
        return exc.errno == errno.EPERM
    return True


def command_of(pid: int) -> str | None:
    """Read the process command line with ps; None when it cannot be read."""
    import subprocess

    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def _is_our_command(command: str) -> bool:
    """Only a lise_web/uvicorn server command may be signalled."""
    words = command.split()
    return any(name in command for name in ("lise_web", "lise-web")) and (
        "serve" in words or "uvicorn" in words
    )


def _pid_is_ours(pid: int, command: Callable[[int], str | None]) -> bool:
    text = command(pid)
    return text is not None and _is_our_command(text)


def _clear_pid(paths: DataPaths) -> None:
    with contextlib.suppress(OSError):
        paths.pid.unlink()


def _verified_pid(paths: DataPaths, command: Callable[[int], str | None]) -> int | None:
    """The pid file is authoritative only while it still names our process."""
    pid = _read_pid(paths)
    if pid is None:
        return None
    if not is_alive(pid) or not _pid_is_ours(pid, command):
        _clear_pid(paths)
        return None
    return pid


def _read_pid(paths: DataPaths) -> int | None:
    try:
        raw = paths.pid.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _write_pid(paths: DataPaths, pid: int) -> None:
    """Replace the pid file atomically; the temp file is private by default."""
    fd, temporary = tempfile.mkstemp(prefix=".lise-web.pid.", dir=paths.root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(f"{pid}\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, paths.pid)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _log_tail(path: Path, lines: int = 20) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])


@contextlib.contextmanager
def _start_lock(paths: DataPaths) -> Iterator[None]:
    """One start at a time; degrade to no locking where fcntl is absent."""
    try:
        import fcntl
    except ImportError:
        yield
        return
    fd = os.open(paths.lock, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        os.fchmod(fd, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                raise LaunchError(f"lise-web is already starting (lock: {paths.lock})") from exc
            raise
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _spawn(paths: DataPaths, argv: Sequence[str]) -> Any:
    """Launch the server detached, with its output in the data directory."""
    import subprocess

    log = paths.log.open("ab")
    try:
        return subprocess.Popen(  # fixed interpreter and module, no shell
            [sys.executable, "-m", "lise_web", *argv],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        log.close()


def start_server(
    paths: DataPaths,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    model: str = "",
    base_url: str = "",
    api_key_env: str = "",
    timeout: float = 30.0,
    probe: Callable[[str], bool] = probe_health,
    spawn: Callable[[DataPaths, Sequence[str]], Any] = _spawn,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    command: Callable[[int], str | None] | None = None,
) -> ServerInfo:
    """Start the server in the background and wait until it answers health."""
    paths.ensure()
    url = _base_url(host, port)
    if command is None:
        command = command_of

    with _start_lock(paths):
        running = _verified_pid(paths, command)
        if running is not None:
            detail = _log_tail(paths.log)
            state = "running" if probe(url) else "starting or unhealthy"
            raise LaunchError(
                f"lise-web is already {state} at {url} (pid {running});"
                f" log: {paths.log}" + (f"\n{detail}" if detail else "")
            )

        argv = [
            "serve",
            "--data-dir",
            str(paths.root),
            "--host",
            host,
            "--port",
            str(port),
        ]
        # Only real values go on the command line: never an empty flag and
        # never the key itself, only the name of the env var holding it.
        if model:
            argv += ["--model", model]
        if base_url:
            argv += ["--base-url", base_url]
        if api_key_env:
            argv += ["--api-key-env", api_key_env]

        process = spawn(paths, argv)
        pid = int(getattr(process, "pid", 0) or 0)
        deadline = clock() + max(1.0, timeout)
        while clock() < deadline:
            polled = getattr(process, "poll", None)
            exited = polled() if callable(polled) else None
            if exited is not None:
                detail = _log_tail(paths.log)
                _clear_pid(paths)
                raise LaunchError(
                    f"lise-web exited with code {exited} during start; log: {paths.log}"
                    + (f"\n{detail}" if detail else "")
                )
            if probe(url):
                _write_pid(paths, pid)
                return ServerInfo(pid=pid, url=url, data_dir=paths.root, log=paths.log)
            sleep(0.2)
        _clear_pid(paths)
        killer = getattr(process, "kill", None)
        if callable(killer):
            killer()
        elif pid > 0:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
        detail = _log_tail(paths.log)
        raise LaunchError(
            f"lise-web did not answer {url}{_HEALTH_PATH} within {timeout:.0f}s;"
            f" log: {paths.log}" + (f"\n{detail}" if detail else "")
        )


def _wait_until_gone(
    pid: int,
    *,
    timeout: float,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> bool:
    deadline = clock() + max(1.0, timeout)
    while clock() < deadline:
        if not is_alive(pid):
            return True
        sleep(0.1)
    return not is_alive(pid)


def stop_server(
    paths: DataPaths,
    *,
    timeout: float = 10.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    command: Callable[[int], str | None] | None = None,
) -> bool:
    """Stop a background server; True when one was stopped."""
    if command is None:
        command = command_of
    pid = _verified_pid(paths, command)
    if pid is None:
        return False
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGTERM)  # uvicorn shuts down gracefully
    if _wait_until_gone(pid, timeout=timeout, sleep=sleep, clock=clock):
        _clear_pid(paths)
        return True
    if not _pid_is_ours(pid, command):
        # The pid was reused after SIGTERM: never signal the new owner.
        _clear_pid(paths)
        return True
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGKILL)  # the server ignored a graceful stop
    stopped = _wait_until_gone(pid, timeout=1.0, sleep=sleep, clock=clock)
    _clear_pid(paths)
    return stopped


def status_of(
    paths: DataPaths,
    *,
    port: int = DEFAULT_PORT,
    host: str = DEFAULT_HOST,
    probe: Callable[[str], bool] = probe_health,
    command: Callable[[int], str | None] | None = None,
) -> dict[str, Any]:
    """One machine-readable status for scripts and the CLI."""
    if command is None:
        command = command_of
    pid = _verified_pid(paths, command)
    url = _base_url(host, port)
    alive = pid is not None
    return {
        "running": alive,
        "healthy": alive and probe(url),
        "pid": pid,
        "url": url,
        "data_dir": str(paths.root),
        "log": str(paths.log),
    }


def _start_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lise-web start",
        description="Start the local web service in the background and open it.",
    )
    parser.add_argument("--data-dir", type=Path, default=None, dest="data_dir")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--model", default="")
    parser.add_argument("--base-url", default="", dest="base_url")
    parser.add_argument("--api-key-env", default="", dest="api_key_env")
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--open", dest="open_browser", action="store_true", default=True)
    parser.add_argument("--no-open", dest="open_browser", action="store_false")
    return parser


def start_command(argv: Sequence[str] | None = None) -> int:
    """CLI: start the service and tell the human where it is."""
    args = _start_parser().parse_args(argv)
    paths = DataPaths.from_root(args.data_dir or default_data_dir())
    try:
        info = start_server(
            paths,
            host=str(args.host),
            port=int(args.port),
            model=str(args.model),
            base_url=str(args.base_url),
            api_key_env=str(args.api_key_env),
            timeout=float(args.timeout),
        )
    except LaunchError as exc:
        print(f"lise-web start: {exc}", file=sys.stderr)
        return 1
    print(f"lise-web is running at {info.url}")
    print(f"data: {info.data_dir}")
    print(f"log:  {info.log}")
    print("stop: lise-web stop")
    if args.open_browser:
        with contextlib.suppress(Exception):
            webbrowser.open(info.url)
    return 0


def stop_command(argv: Sequence[str] | None = None) -> int:
    """CLI: stop the background service started by lise-web start."""
    parser = argparse.ArgumentParser(prog="lise-web stop", description="Stop the local service.")
    parser.add_argument("--data-dir", type=Path, default=None, dest="data_dir")
    args = parser.parse_args(argv)
    paths = DataPaths.from_root(args.data_dir or default_data_dir())
    if stop_server(paths):
        print("lise-web stopped")
        return 0
    print("lise-web was not running")
    return 0


def status_command(argv: Sequence[str] | None = None) -> int:
    """CLI: print whether the service runs and where."""
    parser = argparse.ArgumentParser(prog="lise-web status", description="Show the service state.")
    parser.add_argument("--data-dir", type=Path, default=None, dest="data_dir")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    paths = DataPaths.from_root(args.data_dir or default_data_dir())
    state = status_of(paths, port=int(args.port))
    if state["healthy"]:
        print(f"lise-web is running at {state['url']} (pid {state['pid']})")
        return 0
    if state["running"]:
        print(f"lise-web is starting or unhealthy (pid {state['pid']}), log: {state['log']}")
        return 1
    print("lise-web is stopped")
    return 1

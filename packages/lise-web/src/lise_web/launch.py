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

Requires serve --data-dir (feat/11c-config): start spawns that flag, so merging
this module before the config branch leaves start unable to parse its argv.

Residual assumptions: a pid can still be reused between the ps check and a
signal (the command is re-checked before SIGKILL); ps must be available for
stop/status to be authoritative - when it is not, the pid file is left alone
and the commands report "unknown" instead of guessing; directories created
here are 0700, an already existing wider directory only produces a warning.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import os
import shlex
import signal
import stat
import sys
import tempfile
import time
import webbrowser
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "DataPaths",
    "LaunchError",
    "PidCheck",
    "PidState",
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

PidState = Literal["absent", "ours", "foreign", "unknown"]


class LaunchError(RuntimeError):
    """Starting or stopping the local server failed, with a readable reason."""


@dataclass(frozen=True)
class PidCheck:
    """What the pid file names right now, and whether we dare to signal it."""

    pid: int | None
    state: PidState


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
        try:
            path.mkdir(parents=True, mode=0o700)
        except FileExistsError:
            try:
                # Report the target's mode when the path itself is a symlink.
                mode = os.stat(path).st_mode & 0o777
            except OSError:
                mode = None
            if mode is not None and mode & 0o077:
                print(
                    f"lise-web: warning: {path} has mode {mode:04o}, expected 0700",
                    file=sys.stderr,
                )
        else:
            path.chmod(0o700)

    @staticmethod
    def _private_fd(path: Path, label: str, *, append: bool = False) -> int:
        """Open a private file without following a symlink planted by anyone."""
        flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        if append:
            flags |= os.O_APPEND
        try:
            fd = os.open(path, flags, 0o600)
        except OSError as exc:
            raise LaunchError(f"cannot safely open {label} {path}: {exc.strerror}") from exc
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            os.close(fd)
            raise
        return fd

    def ensure(self) -> None:
        """Create the private layout the server expects; idempotent."""
        try:
            root_stat = os.lstat(self.root)
        except FileNotFoundError:
            pass
        else:
            if stat.S_ISLNK(root_stat.st_mode):
                raise LaunchError(f"refuse to use a symlinked data directory: {self.root}")
        self._private_dir(self.root)
        self._private_dir(self.artifacts)
        os.close(self._private_fd(self.log, "log"))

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
    shown = "127.0.0.1" if host in ("0.0.0.0", "::") else host  # nosec B104
    if ":" in shown and not shown.startswith("["):
        shown = f"[{shown}]"
    return f"http://{shown}:{port}"


def probe_health(url: str, *, timeout: float = 1.5) -> bool:
    """True when the health endpoint answers 200; never raises."""
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(url + _HEALTH_PATH, timeout=timeout) as response:  # nosec B310
            return int(response.status) == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _health_identity(url: str, *, timeout: float = 0.75) -> int | None:
    """The pid the running server reports on /api/health, or None.

    The launcher starts the server itself, so the server's own answer is proof
    enough to stop it where ps is unavailable (containers, restricted hosts).
    """
    import json
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(url + _HEALTH_PATH, timeout=timeout) as response:  # nosec B310
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:  # a missing server is a fact, not an error
        return None
    value = payload.get("pid") if isinstance(payload, dict) else None
    return value if isinstance(value, int) and value > 0 else None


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
    """Only python -m lise_web serve or lise-web serve, with serve adjacent."""
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    module_form = (
        len(words) >= 4 and words[1] == "-m" and words[2] == "lise_web" and words[3] == "serve"
    )
    script_form = len(words) >= 2 and Path(words[0]).name == "lise-web" and words[1] == "serve"
    return module_form or script_form


def _clear_pid(paths: DataPaths) -> None:
    with contextlib.suppress(OSError):
        paths.pid.unlink()


def _read_pid(paths: DataPaths) -> int | None:
    try:
        raw = paths.pid.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _check_pid(
    paths: DataPaths,
    command: Callable[[int], str | None],
    *,
    identity: int | None = None,
) -> PidCheck:
    """Classify the pid file; only "unknown" leaves it untouched.

    Identity is the pid the live server reports on /api/health. It is the
    strongest evidence available: when ps is missing, the server itself still
    says which process owns the port, so a stop does not have to guess.
    """
    pid = _read_pid(paths)
    if pid is None or pid <= 0 or not is_alive(pid):
        _clear_pid(paths)
        return PidCheck(None, "absent")
    text = command(pid)
    if text is not None and _is_our_command(text):
        return PidCheck(pid, "ours")
    if identity is not None and identity == pid:
        return PidCheck(pid, "ours")
    if text is None:
        return PidCheck(pid, "unknown")
    _clear_pid(paths)
    return PidCheck(None, "foreign")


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
        print(
            "lise-web: warning: fcntl unavailable; concurrent starts are not locked",
            file=sys.stderr,
        )
        yield
        return
    fd = DataPaths._private_fd(paths.lock, "lock")
    try:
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


def _kill_group(pid: int) -> None:
    """Kill the whole detached process group; raise when unavailable."""
    pgid = os.getpgid(pid)
    os.killpg(pgid, signal.SIGKILL)


def _spawn(paths: DataPaths, argv: Sequence[str]) -> Any:
    """Launch the server detached, with its output in the data directory."""
    import subprocess

    fd = DataPaths._private_fd(paths.log, "log", append=True)
    with os.fdopen(fd, "ab") as log:
        return subprocess.Popen(  # fixed interpreter and module, no shell
            [sys.executable, "-m", "lise_web", *argv],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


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
    identity: int | None = None,
    kill: Callable[[int], None] | None = None,
) -> ServerInfo:
    """Start the server in the background and wait until it answers health."""
    paths.ensure()
    url = _base_url(host, port)
    if command is None:
        command = command_of
    if kill is None:
        kill = _kill_group

    with _start_lock(paths):
        check = _check_pid(paths, command, identity=identity)
        if check.state == "unknown":
            raise LaunchError(
                f"cannot verify existing pid {check.pid}: ps is unavailable or denied;"
                f" refusing to start; pid file left untouched; log: {paths.log}"
            )
        if check.state == "ours":
            detail = _log_tail(paths.log)
            state = "running" if probe(url) else "starting or unhealthy"
            raise LaunchError(
                f"lise-web is already {state} at {url} (pid {check.pid});"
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
        # Visible to stop/status while health has not answered yet.
        _write_pid(paths, pid)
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
                return ServerInfo(pid=pid, url=url, data_dir=paths.root, log=paths.log)
            sleep(0.2)
        _clear_pid(paths)
        try:
            kill(pid)
        except (OSError, AttributeError):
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
    identity: int | None = None,
) -> bool:
    """Stop a background server; True when one was stopped, else False."""
    if command is None:
        command = command_of
    check = _check_pid(paths, command, identity=identity)
    if check.state == "unknown":
        raise LaunchError(
            f"cannot verify pid {check.pid}: ps is unavailable or denied;"
            f" refusing to signal; pid file left untouched; log: {paths.log}"
        )
    if check.pid is None:
        return False
    pid = check.pid
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGTERM)  # uvicorn shuts down gracefully
    if _wait_until_gone(pid, timeout=timeout, sleep=sleep, clock=clock):
        _clear_pid(paths)
        return True
    recheck = _check_pid(paths, command, identity=identity)
    if recheck.state == "unknown":
        raise LaunchError(
            f"cannot re-verify pid {pid} before SIGKILL; refusing to signal;"
            f" pid file left untouched; log: {paths.log}"
        )
    if recheck.state != "ours":
        # The pid died or was reused: never signal the new owner.
        return True
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGKILL)  # the server ignored a graceful stop
    if not _wait_until_gone(pid, timeout=1.0, sleep=sleep, clock=clock):
        raise LaunchError(f"lise-web pid {pid} did not exit after SIGKILL; log: {paths.log}")
    _clear_pid(paths)
    return True


def status_of(
    paths: DataPaths,
    *,
    port: int = DEFAULT_PORT,
    host: str = DEFAULT_HOST,
    probe: Callable[[str], bool] = probe_health,
    command: Callable[[int], str | None] | None = None,
    identity: int | None = None,
) -> dict[str, Any]:
    """One machine-readable status for scripts and the CLI."""
    if command is None:
        command = command_of
    check = _check_pid(paths, command, identity=identity)
    url = _base_url(host, port)
    running: bool | Literal["unknown"] = (
        "unknown" if check.state == "unknown" else check.pid is not None
    )
    return {
        "running": running,
        "healthy": running is True and probe(url),
        "pid": check.pid,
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
    identity = (
        None
        if _read_pid(paths) is None
        else _health_identity(_base_url(str(args.host), int(args.port)))
    )
    try:
        info = start_server(
            paths,
            host=str(args.host),
            port=int(args.port),
            model=str(args.model),
            base_url=str(args.base_url),
            api_key_env=str(args.api_key_env),
            timeout=float(args.timeout),
            identity=identity,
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
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    paths = DataPaths.from_root(args.data_dir or default_data_dir())
    identity = (
        None
        if _read_pid(paths) is None
        else _health_identity(_base_url(str(args.host), int(args.port)))
    )
    try:
        stopped = stop_server(paths, identity=identity)
    except LaunchError as exc:
        print(f"lise-web stop: {exc}", file=sys.stderr)
        return 1
    if stopped:
        print("lise-web stopped")
        return 0
    print("lise-web was not running")
    return 0


def status_command(argv: Sequence[str] | None = None) -> int:
    """CLI: print whether the service runs and where."""
    parser = argparse.ArgumentParser(prog="lise-web status", description="Show the service state.")
    parser.add_argument("--data-dir", type=Path, default=None, dest="data_dir")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    paths = DataPaths.from_root(args.data_dir or default_data_dir())
    identity = (
        None
        if _read_pid(paths) is None
        else _health_identity(_base_url(str(args.host), int(args.port)))
    )
    state = status_of(paths, host=str(args.host), port=int(args.port), identity=identity)
    if state["running"] == "unknown":
        print(
            f"lise-web status unknown for pid {state['pid']}:"
            f" cannot verify the command (ps required); log: {state['log']}"
        )
        return 1
    if state["healthy"]:
        print(f"lise-web is running at {state['url']} (pid {state['pid']})")
        return 0
    if state["running"]:
        print(f"lise-web is starting or unhealthy (pid {state['pid']}), log: {state['log']}")
        return 1
    print("lise-web is stopped")
    return 1

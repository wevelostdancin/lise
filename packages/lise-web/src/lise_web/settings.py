"""Settings API state: validate, persist and test a local configuration.

The API key is write-only here. A key supplied through PUT lives only in
memory for the next connection test; it is never saved in config.toml, logged,
or included in any response. GET reports only whether a key is present.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from lise import __version__
from lise.config import Config, default_config_path, save_config
from lise.kernel import LiseStore
from lise.llm import UrllibTransport
from lise.models import ValidationError
from lise.packs import import_pack
from lise.store import SqliteCorpusStore

__all__ = ["SettingsStore", "cheap_model_check", "import_pack_path", "setup_status"]

_LANGUAGES = ("ru", "en")
_ALLOWED_FIELDS = frozenset({"model", "base_url", "lang", "data_dir", "api_key"})
_CHECK_TIMEOUT = 10.0
Checker = Callable[[str, str, str], tuple[bool, str | None]]


def _redact(message: str, *secrets: str) -> str:
    for secret in secrets:
        if secret:
            message = message.replace(secret, "[redacted]")
    return message


def cheap_model_check(model: str, base_url: str, api_key: str = "") -> tuple[bool, str | None]:
    """Send one max_tokens=1 chat completion; return (ok, error-without-key)."""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
    }
    url = base_url.rstrip("/") + "/chat/completions"
    try:
        status, _, _ = UrllibTransport().post(
            url,
            headers=headers,
            body=json.dumps(payload).encode("utf-8"),
            timeout=_CHECK_TIMEOUT,
        )
    except Exception as exc:  # a provider error must never become a 500
        return False, _redact(str(exc), api_key)
    if status != 200:
        return False, f"HTTP {status}"
    return True, None


@dataclass
class SettingsStore:
    """One mutable config snapshot shared by the settings endpoints."""

    config: Config
    path: Path = field(default_factory=default_config_path)
    checker: Checker = field(default=cheap_model_check, repr=False)
    #: Transient key accepted by PUT for the next connection test only.
    _runtime_key: str = field(default="", repr=False)

    @classmethod
    def from_disk(cls, path: Path | None = None) -> SettingsStore:
        from lise.config import load_config

        target = Path(path) if path is not None else default_config_path()
        return cls(config=load_config(target), path=target)

    def snapshot(self) -> dict[str, Any]:
        """Return the public settings; a key value is never a field here."""
        cfg = self.config
        return {
            "model": cfg.model,
            "base_url": cfg.base_url,
            "api_key_env": cfg.api_key_env,
            "key_configured": bool(os.environ.get(cfg.api_key_env, "").strip()),
            "lang": cfg.lang,
            "data_dir": str(cfg.data_dir),
            "config_path": str(self.path),
            "version": __version__,
        }

    def validate_patch(self, raw: Any) -> tuple[dict[str, Any], str]:
        """Validate a PUT body and separate config fields from the write-only key.

        The api_key field is accepted solely as a parameter of the connection
        check: it is kept in memory for POST /api/settings/test and is never
        persisted, logged or returned.
        """
        if not isinstance(raw, Mapping):
            raise ValidationError("body must be a JSON object")
        unknown = sorted(set(raw) - _ALLOWED_FIELDS)
        if unknown:
            raise ValidationError("unknown setting(s): " + ", ".join(unknown))
        patch: dict[str, Any] = {}
        runtime_key = ""
        for name, value in raw.items():
            if not isinstance(value, str):
                raise ValidationError(f"{name} must be a string")
            if name == "base_url":
                parsed = urlsplit(value)
                if parsed.scheme not in ("http", "https") or not parsed.netloc:
                    raise ValidationError("base_url must be an http or https URL with a host")
            elif name == "lang" and value not in _LANGUAGES:
                raise ValidationError("lang must be 'ru' or 'en'")
            elif name == "data_dir" and not Path(value).is_absolute():
                raise ValidationError("data_dir must be an absolute path")
            if name == "api_key":
                runtime_key = value
            else:
                patch[name] = Path(value) if name == "data_dir" else value
        return patch, runtime_key

    def update(self, raw: Any) -> Config:
        """Apply a validated patch, persist it with 0600 and return the config."""
        patch, runtime_key = self.validate_patch(raw)
        if "api_key" in raw:
            self._runtime_key = runtime_key
        if patch:
            cfg = replace(self.config, **patch)
            save_config(cfg, self.path)
            self.config = cfg
        return self.config

    def test_connection(self) -> dict[str, Any]:
        """One cheap call; no key value enters the report."""
        cfg = self.config
        model = cfg.model
        if not model.strip():
            return {"ok": False, "model": model, "latency_ms": 0, "error": "model not configured"}
        key = self._runtime_key or os.environ.get(cfg.api_key_env, "")
        if not key:
            return {"ok": False, "model": model, "latency_ms": 0, "error": "api key not configured"}
        started = time.monotonic()
        try:
            ok, error = self.checker(model, cfg.base_url, key)
        except Exception as exc:  # a broken injected checker must not leak a key
            ok, error = False, str(exc)
        latency_ms = int((time.monotonic() - started) * 1000)
        if error:
            error = _redact(error, key, os.environ.get(cfg.api_key_env, ""))
        return {"ok": ok, "model": model, "latency_ms": latency_ms, "error": error}


def setup_status(store: LiseStore, settings: SettingsStore) -> dict[str, Any]:
    """Report what the first-run wizard still needs, without inventing data."""
    cfg = settings.config
    papers = SqliteCorpusStore(store).count(kind="paper")
    snapshot = settings.snapshot()
    return {
        "needs_setup": not settings.path.is_file() or not cfg.model.strip() or papers == 0,
        "data_dir": str(cfg.data_dir),
        "config_path": str(settings.path),
        "papers": papers,
        "model_configured": bool(cfg.model.strip()),
        "key_configured": bool(snapshot["key_configured"]),
        "lang": cfg.lang,
        "version": __version__,
    }


def import_pack_path(path: Any, store: LiseStore, artifacts: Any) -> dict[str, Any]:
    """Import a pack from an absolute existing file; refusals carry reasons."""
    if not isinstance(path, str) or not Path(path).is_absolute() or not Path(path).is_file():
        raise ValidationError("path must be an absolute path to an existing file")
    try:
        report = import_pack(store, Path(path), artifact_store=artifacts)
    except (ValidationError, OSError, ValueError) as exc:
        raise ValidationError(str(exc)) from exc
    return {
        "ok": True,
        "path": path,
        "imported": dict(report.imported),
        "links": report.links,
        "artifacts": report.artifacts,
        "quotes_checked": report.quotes_checked,
    }

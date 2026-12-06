"""Local-first configuration for lise: a small TOML file with strict validation.

Only the *name* of the API-key environment variable is stored here. The key
itself stays in the environment and never reaches this file, the database, a
log line or an HTTP response.

Priority for every setting: CLI flag > environment > file > default.
"""

from __future__ import annotations

import json
import os
import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from lise.llm import DEFAULT_BASE_URL
from lise.models import ValidationError

__all__ = [
    "Config",
    "default_config_path",
    "default_data_dir",
    "load_config",
    "resolve_config",
    "save_config",
]

DEFAULT_API_KEY_ENV = "LISE_LLM_API_KEY"  # pragma: allowlist secret
_LANGUAGES = ("ru", "en")
_SECTIONS: dict[str, tuple[str, ...]] = {
    "model": ("model", "base_url", "api_key_env"),
    "data": ("dir",),
    "ui": ("lang",),
}
#: TOML key -> Config field name.
_FIELDS = {
    "model": "model",
    "base_url": "base_url",
    "api_key_env": "api_key_env",  # pragma: allowlist secret
    "dir": "data_dir",
    "lang": "lang",
}
_ENV_NAMES = {
    "model": ("LISE_LLM_MODEL", "LISE_MODEL"),
    "base_url": ("LISE_LLM_BASE_URL", "LISE_BASE_URL"),
    "api_key_env": ("LISE_LLM_API_KEY_ENV", "LISE_API_KEY_ENV"),  # pragma: allowlist secret
    "data_dir": ("LISE_DATA_DIR",),
    "lang": ("LISE_LANG",),
}
_FIELD_NAMES = ("model", "base_url", "api_key_env", "data_dir", "lang")


def default_config_path() -> Path:
    """Return $XDG_CONFIG_HOME/lise/config.toml (or ~/.config/lise/config.toml)."""
    root = os.environ.get("XDG_CONFIG_HOME")
    base = Path(root) if root else Path.home() / ".config"
    return base / "lise" / "config.toml"


def default_data_dir() -> Path:
    """Return $XDG_DATA_HOME/lise (or ~/.local/share/lise)."""
    root = os.environ.get("XDG_DATA_HOME")
    base = Path(root) if root else Path.home() / ".local" / "share"
    return base / "lise"


@dataclass(frozen=True)
class Config:
    """The persisted settings. No API key value is a field of this class."""

    model: str = ""
    base_url: str = DEFAULT_BASE_URL
    api_key_env: str = DEFAULT_API_KEY_ENV
    data_dir: Path = field(default_factory=default_data_dir)
    lang: str = "ru"


def _as_string(value: Any, where: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{where} must be a string")
    return value


def _validated(cfg: Config) -> Config:
    """Check the cross-field rules shared by loading, saving and resolving."""
    _as_string(cfg.model, "model")
    base_url = _as_string(cfg.base_url, "base_url")
    parsed = urlsplit(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValidationError("base_url must be an http or https URL with a host")
    _as_string(cfg.api_key_env, "api_key_env")
    if cfg.lang not in _LANGUAGES:
        raise ValidationError("lang must be 'ru' or 'en'")
    if not isinstance(cfg.data_dir, Path):
        raise ValidationError("data_dir must be a path")
    return cfg


def load_config(path: Path | str | None = None) -> Config:
    """Read config.toml; a missing file is a default config, not an error.

    Unknown keys and sections are a ValidationError: a typo must not silently
    turn into a default the user did not ask for.
    """
    target = Path(path) if path is not None else default_config_path()
    try:
        raw = target.read_bytes()
    except FileNotFoundError:
        return _validated(Config())
    try:
        document = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ValidationError(f"invalid config at {target}: {exc}") from exc

    values: dict[str, Any] = {}
    for section, entries in document.items():
        if section not in _SECTIONS:
            raise ValidationError(f"unknown config section [{section}] in {target}")
        if not isinstance(entries, Mapping):
            raise ValidationError(f"config section [{section}] must be a table in {target}")
        for key, value in entries.items():
            if key not in _SECTIONS[section]:
                raise ValidationError(f"unknown config key [{section}].{key} in {target}")
            where = f"[{section}].{key}"
            name = _FIELDS[key]
            text = _as_string(value, where)
            values[name] = Path(text) if name == "data_dir" else text
    return _validated(Config(**values))


def _render(cfg: Config) -> str:
    """Serialize the config as TOML basic strings (JSON escaping is a subset)."""

    def quoted(value: str) -> str:
        return json.dumps(value, ensure_ascii=False)

    lines = [
        "[model]",
        f"model = {quoted(cfg.model)}",
        f"base_url = {quoted(cfg.base_url)}",
        f"api_key_env = {quoted(cfg.api_key_env)}",
        "",
        "[data]",
        f"dir = {quoted(str(cfg.data_dir))}",
        "",
        "[ui]",
        f"lang = {quoted(cfg.lang)}",
        "",
    ]
    return "\n".join(lines)


def save_config(cfg: Config, path: Path | str) -> Path:
    """Atomically write config.toml with a 0700 directory and a 0600 file.

    The temporary file lives in the same directory, so os.replace is atomic;
    fchmod on its descriptor fixes the mode before it becomes visible.
    """
    _validated(cfg)
    target = Path(path)
    directory = target.parent
    created = not directory.exists()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if created:
        directory.chmod(0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(_render(cfg))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return target


def resolve_config(
    cli_overrides: Mapping[str, Any] | None = None,
    path: Path | str | None = None,
) -> Config:
    """Layer environment and CLI values on top of the file config."""
    cfg = load_config(path)
    values: dict[str, Any] = {}
    for name, env_names in _ENV_NAMES.items():
        # The first name is canonical; the rest are compatibility aliases.
        for env_name in env_names:
            raw = os.environ.get(env_name)
            if raw:
                values[name] = Path(raw) if name == "data_dir" else raw
                break
    for name in _FIELD_NAMES:
        if cli_overrides is None or name not in cli_overrides:
            continue
        raw = cli_overrides[name]
        if raw is None:
            continue
        values[name] = Path(raw) if name == "data_dir" and not isinstance(raw, Path) else raw
    if not values:
        return cfg
    return _validated(replace(cfg, **values))

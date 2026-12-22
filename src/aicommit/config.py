"""Load and resolve configuration: defaults, config file, environment, flags."""

from __future__ import annotations

import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - exercised by the 3.10 CI job
    import tomli as tomllib

from aicommit.conventional import is_valid_scope, is_valid_type
from aicommit.errors import ConfigError

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_MAX_DIFF_BYTES = 100_000
# Seconds to wait for each API attempt. The SDK's own default is ten minutes, far
# too long for an interactive command that is waiting on a short message.
DEFAULT_TIMEOUT_SECONDS = 60.0
CONFIG_FILENAME = ".aicommit.toml"
ENV_FILENAME = ".env"
# The only variables taken from a `.env` file. A repository's `.env` is not trusted to
# set anything else: ANTHROPIC_BASE_URL, for example, would send the API key elsewhere.
ENV_FILE_KEYS = ("ANTHROPIC_API_KEY", "AICOMMIT_MODEL")
_STRING_KEYS = ("model", "type", "scope")


@dataclass(frozen=True)
class Config:
    """Resolved, immutable configuration for a single run."""

    model: str = DEFAULT_MODEL
    commit_type: str | None = None
    scope: str | None = None
    max_diff_bytes: int = DEFAULT_MAX_DIFF_BYTES
    timeout: float = DEFAULT_TIMEOUT_SECONDS


def _config_file_path(root: Path | None = None) -> Path | None:
    """Return the first config file found: the current directory, the
    repository root `root`, then XDG.

    The root counts so that a project's file applies when aicommit runs from a
    subdirectory, as `git commit` does.
    """
    for directory in (Path("."), root):
        if directory is not None and (directory / CONFIG_FILENAME).is_file():
            return directory / CONFIG_FILENAME
    xdg_home = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_home) if xdg_home else Path.home() / ".config"
    candidate = base / "aicommit" / "config.toml"
    return candidate if candidate.is_file() else None


def _load_config_file(root: Path | None = None) -> dict:
    """Return the parsed config file, or `{}` if none exists.

    Raises `ConfigError` (exit 1) if a config file exists but is malformed.
    """
    path = _config_file_path(root)
    if path is None:
        return {}
    try:
        with path.open("rb") as config_file:
            data = tomllib.load(config_file)
    except (tomllib.TOMLDecodeError, OSError) as error:
        raise ConfigError(str(path), detail=str(error)) from error
    _validate_config_file(str(path), data)
    return data


def _validate_config_file(path: str, data: dict) -> None:
    """Raise `ConfigError` if a known key has the wrong type or value."""
    for key in _STRING_KEYS:
        if key in data and not isinstance(data[key], str):
            raise ConfigError(path, detail=f"{key} must be a string")
    if "type" in data and not is_valid_type(data["type"]):
        raise ConfigError(path, detail="type must be a lower-case word such as feat")
    if "scope" in data and not is_valid_scope(data["scope"]):
        raise ConfigError(
            path, detail="scope must be one line without parentheses or colons"
        )
    if "max_diff_bytes" in data:
        value = data["max_diff_bytes"]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ConfigError(path, detail="max_diff_bytes must be a positive integer")
    if "timeout" in data:
        value = data["timeout"]
        # TOML allows inf and nan; neither is a number of seconds to wait.
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0
        ):
            raise ConfigError(path, detail="timeout must be a positive, finite number")


def _parse_env_value(raw: str) -> str:
    """The value inside its quotes, or before a ` # comment` when unquoted.

    A quoted value may be followed by a comment (`KEY="value"  # note`), as dotenv files
    allow; the quotes used to be kept then, so the API key sent had a `"` at each end.
    """
    value = raw.strip()
    if value[:1] in ("'", '"'):
        end = value.find(value[0], 1)
        if end != -1:
            rest = value[end + 1 :].strip()
            if not rest or rest.startswith("#"):
                return value[1:end]
    return value.split(" #", 1)[0].strip()


def load_env_file(path: Path) -> list[str]:
    """Load `KEY=VALUE` lines from a `.env` file into the environment.

    Only names in `ENV_FILE_KEYS` are read, and a variable that is already set in
    the environment is never overridden. Blank lines, `#` comments and an
    `export ` prefix are accepted. A missing or unreadable file is ignored.
    Returns the names that were set.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    loaded: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :]
        key, separator, raw_value = stripped.partition("=")
        key = key.strip()
        if not separator or key not in ENV_FILE_KEYS or key in os.environ:
            continue
        value = _parse_env_value(raw_value)
        if value:
            os.environ[key] = value
            loaded.append(key)
    return loaded


def load_config(
    *,
    model: str | None = None,
    commit_type: str | None = None,
    scope: str | None = None,
    root: Path | None = None,
) -> Config:
    """Resolve a `Config` from defaults, an optional config file, the
    environment, and CLI flags.

    Precedence (lowest to highest):
    - `model`: built-in default < config file `model` < `AICOMMIT_MODEL` <
      `--model`.
    - `commit_type`/`scope`: built-in default (`None`) < config file
      (`type`/`scope`) < `--type`/`--scope`.
    - `max_diff_bytes` and `timeout`: built-in default < config file.

    `root` is the repository root, searched for `.aicommit.toml` after the
    current directory.
    """
    file_data = _load_config_file(root)
    resolved_model = (
        model
        or os.environ.get("AICOMMIT_MODEL")
        or file_data.get("model")
        or DEFAULT_MODEL
    )
    resolved_commit_type = commit_type or file_data.get("type")
    resolved_scope = scope or file_data.get("scope")
    resolved_max_diff_bytes = file_data.get("max_diff_bytes", DEFAULT_MAX_DIFF_BYTES)
    resolved_timeout = float(file_data.get("timeout", DEFAULT_TIMEOUT_SECONDS))
    return Config(
        model=resolved_model,
        commit_type=resolved_commit_type,
        scope=resolved_scope,
        max_diff_bytes=resolved_max_diff_bytes,
        timeout=resolved_timeout,
    )

"""Environment loader for the test suite.

The data root is ``${HOME_AI_DATA:-~/home-ai}`` and the environment file is
``<data root>/.env``. ``.env.example`` at the repo root owns the key list; this
module hard-codes none of it.

Rules:
- ``KEY=VALUE`` lines, split on the first ``=``; surrounding whitespace is
  stripped; the value is otherwise verbatim (no quote removal, no inline
  comments, no interpolation).
- Blank lines and lines starting with ``#`` are ignored.
- Any other line is an error naming the file and line number.
- ``os.environ`` is overlaid on top, so a shell export overrides the file and a
  key exported only in the shell is present too.
- A missing file is an error, never an empty result.
"""

import os
from pathlib import Path

DEFAULT_DATA_ROOT = "~/home-ai"
ENV_FILE_NAME = ".env"
EXAMPLE_FILE_NAME = ".env.example"


class Env(dict):
    """The loaded key/value pairs plus the path they were read from.

    ``repr`` and ``str`` name the path and the keys only, never a value: pytest
    prints a failing frame's arguments and locals, and this mapping holds
    ``HA_TOKEN`` and ``ANTHROPIC_API_KEY``.
    """

    def __init__(self, values: dict[str, str], path: Path):
        super().__init__(values)
        self.path = path

    def __repr__(self) -> str:
        return f"{type(self).__name__}(path={str(self.path)!r}, keys={sorted(self)!r})"

    def __str__(self) -> str:
        return repr(self)


def data_root() -> Path:
    """``${HOME_AI_DATA:-~/home-ai}`` with the tilde expanded.

    An empty ``HOME_AI_DATA`` counts as unset, matching the shell's ``:-``.
    """
    return Path(os.path.expanduser(os.environ.get("HOME_AI_DATA") or DEFAULT_DATA_ROOT))


def env_file_path(path: str | os.PathLike | None = None) -> Path:
    if path is None:
        return data_root() / ENV_FILE_NAME
    return Path(os.path.expanduser(os.fspath(path)))


def _parse(text: str, path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"{path}: line {number} is not KEY=VALUE: {raw!r}")
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            raise ValueError(f"{path}: line {number} has an empty key: {raw!r}")
        values[key] = value
    return values


def load_env(path: str | os.PathLike | None = None) -> Env:
    """Read the env file, then overlay ``os.environ``. Raises if the file is absent."""
    resolved = env_file_path(path)
    if not resolved.is_file():
        raise RuntimeError(
            f"{resolved} does not exist. Run `make init` to create it from "
            f"{EXAMPLE_FILE_NAME} (HOME_AI_DATA={resolved.parent})."
        )
    values = _parse(resolved.read_text(), resolved)
    values.update(os.environ)
    return Env(values, resolved)


def require(env: Env, key: str) -> str:
    """Return ``env[key]`` or raise ``RuntimeError`` naming the key, the file and the fix.

    An empty value counts as missing: ``.env.example`` ships secrets blank.
    """
    value = env.get(key, "")
    if value:
        return value
    message = (
        f"{key} is not set. Set it in {env.path} (see {EXAMPLE_FILE_NAME} for the "
        f"key list) or export {key} in the shell."
    )
    if key == "HA_TOKEN":
        message += " HA_TOKEN is a long-lived Home Assistant token created by package H1.0 (onboarding)."
    raise RuntimeError(message)

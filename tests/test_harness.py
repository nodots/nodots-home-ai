"""Self-tests for the harness: env loader, Makefile targets, skip guard, fixtures.

None of these need the stack. Every test here ran red before the code it
covers existed (see the package PR for the captured run).
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
MAKEFILE = REPO / "Makefile"
PYTEST_INI = REPO / "pytest.ini"
CONFTEST = REPO / "tests" / "conftest.py"

DATA_DIRS = ("homeassistant", "whisper", "piper", "ollama", "caddy", "music-assistant", "music", "esphome")


def _environ_without(*keys: str) -> dict[str, str]:
    """A copy of os.environ with the named keys removed.

    ``make test`` exports HOME_AI_DATA into pytest's environment, so any
    subprocess that must observe the Makefile default has to drop it.
    """
    environ = dict(os.environ)
    for key in keys:
        environ.pop(key, None)
    return environ


def _run_pytest_in(directory: Path, *args: str, environ: dict[str, str]) -> subprocess.CompletedProcess:
    """Run a fresh pytest process on ``directory`` using the repo's pytest.ini.

    ``-c`` pins the ini so ``pythonpath = tests`` resolves against the repo
    (pytest resolves ``paths`` ini values against the ini file's directory),
    while ``--rootdir`` keeps conftest discovery inside ``directory``.
    """
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(PYTEST_INI),
            "--rootdir",
            str(directory),
            "-p",
            "no:cacheprovider",
            *args,
            str(directory),
        ],
        cwd=directory,
        capture_output=True,
        text=True,
        env=environ,
        check=False,
    )


# --- helpers.env ------------------------------------------------------------


def test_load_env_parses_file(tmp_path, monkeypatch):
    from helpers.env import load_env

    for key in ("TZ", "PIPER_VOICE", "LAN_IP", "HA_URL", "HA_TOKEN", "EQUALS"):
        monkeypatch.delenv(key, raising=False)

    path = tmp_path / ".env"
    path.write_text(
        "# leading comment\n"
        "\n"
        "TZ=UTC\n"
        "   \n"
        "# HA_TOKEN=commented-out\n"
        "PIPER_VOICE = en_US-lessac-medium\n"
        "LAN_IP=192.168.1.10\n"
        "HA_URL=http://${LAN_IP}:8123\n"
        "EQUALS=a=b\n"
        'QUOTED="kept"\n'
    )

    env = load_env(path)

    assert env["TZ"] == "UTC"
    assert env["PIPER_VOICE"] == "en_US-lessac-medium"
    assert env["LAN_IP"] == "192.168.1.10"
    assert env["HA_URL"] == "http://${LAN_IP}:8123", "no interpolation"
    assert env["EQUALS"] == "a=b", "split on the first = only"
    assert env["QUOTED"] == '"kept"', "values are taken verbatim; quotes are not stripped"
    assert "HA_TOKEN" not in env, "a commented-out line is not a key"
    assert env.path == path


def test_load_env_rejects_line_without_equals(tmp_path):
    from helpers.env import load_env

    path = tmp_path / ".env"
    path.write_text("TZ=UTC\nNOT_A_PAIR\n")

    with pytest.raises(ValueError) as excinfo:
        load_env(path)

    message = str(excinfo.value)
    assert "NOT_A_PAIR" in message
    assert str(path) in message
    assert "line 2" in message


def test_load_env_missing_file_names_make_init(tmp_path):
    from helpers.env import load_env

    path = tmp_path / "absent" / ".env"

    with pytest.raises(RuntimeError) as excinfo:
        load_env(path)

    message = str(excinfo.value)
    assert str(path) in message
    assert "make init" in message
    assert ".env.example" in message


def test_load_env_default_path_follows_home_ai_data(tmp_path, monkeypatch):
    from helpers.env import load_env

    root = tmp_path / "data"
    root.mkdir()
    (root / ".env").write_text("TZ=UTC\n")
    monkeypatch.setenv("HOME_AI_DATA", str(root))
    monkeypatch.delenv("TZ", raising=False)

    env = load_env()

    assert env.path == root / ".env"
    assert env["TZ"] == "UTC"


def test_environ_overrides_file(tmp_path, monkeypatch):
    from helpers.env import load_env

    path = tmp_path / ".env"
    path.write_text("TZ=UTC\nWHISPER_MODEL=tiny-int8\n")
    monkeypatch.setenv("TZ", "Europe/London")
    monkeypatch.setenv("HA_TOKEN", "from-the-shell")
    monkeypatch.delenv("WHISPER_MODEL", raising=False)

    env = load_env(path)

    assert env["TZ"] == "Europe/London", "os.environ wins over the file"
    assert env["WHISPER_MODEL"] == "tiny-int8", "file keys absent from os.environ survive"
    assert env["HA_TOKEN"] == "from-the-shell", "keys only in os.environ are present"


def test_require_returns_present_value(tmp_path, monkeypatch):
    from helpers.env import load_env, require

    path = tmp_path / ".env"
    path.write_text("TZ=UTC\n")
    monkeypatch.delenv("TZ", raising=False)

    assert require(load_env(path), "TZ") == "UTC"


def test_require_missing_ha_token_names_h1_0(tmp_path, monkeypatch):
    from helpers.env import load_env, require

    monkeypatch.delenv("HA_TOKEN", raising=False)
    path = tmp_path / ".env"
    # .env.example ships the key blank; blank must count as missing.
    path.write_text("TZ=UTC\nHA_TOKEN=\n")
    env = load_env(path)

    with pytest.raises(RuntimeError) as excinfo:
        require(env, "HA_TOKEN")

    message = str(excinfo.value)
    assert "HA_TOKEN" in message
    assert str(path) in message
    assert ".env.example" in message
    assert "H1.0" in message


def test_require_other_key_does_not_name_h1_0(tmp_path, monkeypatch):
    from helpers.env import load_env, require

    monkeypatch.delenv("WHISPER_MODEL", raising=False)
    path = tmp_path / ".env"
    path.write_text("TZ=UTC\n")
    env = load_env(path)

    with pytest.raises(RuntimeError) as excinfo:
        require(env, "WHISPER_MODEL")

    message = str(excinfo.value)
    assert "WHISPER_MODEL" in message
    assert str(path) in message
    assert ".env.example" in message
    assert "H1.0" not in message


FAKE_HA_TOKEN = "secret-token-123"
FAKE_ANTHROPIC_API_KEY = "sk-ant-test-456"
FAKE_SECRETS = (FAKE_HA_TOKEN, FAKE_ANTHROPIC_API_KEY)


def test_env_repr_and_str_name_keys_not_values(tmp_path):
    from helpers.env import Env

    path = tmp_path / ".env"
    env = Env({"HA_TOKEN": FAKE_HA_TOKEN, "ANTHROPIC_API_KEY": FAKE_ANTHROPIC_API_KEY}, path)

    renderings = {"repr": repr(env), "str": str(env), "f-string": f"{env}"}

    for name, text in renderings.items():
        for secret in FAKE_SECRETS:
            assert secret not in text, f"{name}(env) contains a value: {text}"
        assert "HA_TOKEN" in text and "ANTHROPIC_API_KEY" in text, f"{name}(env) names no keys: {text}"
        assert str(path) in text, f"{name}(env) does not name the path: {text}"
    assert env["HA_TOKEN"] == FAKE_HA_TOKEN, "item access still returns the value"
    assert env.get("ANTHROPIC_API_KEY") == FAKE_ANTHROPIC_API_KEY
    assert env.path == path


# --- Makefile ---------------------------------------------------------------


def _make(cwd: Path, *args: str, environ: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["make", "-C", str(cwd), "-f", str(MAKEFILE), *args],
        capture_output=True,
        text=True,
        env=environ,
        check=False,
    )


def test_make_init_on_temp_root(tmp_path):
    # The Makefile copies .env.example relative to its working directory, so
    # a stub next to a temp cwd keeps this test independent of H0.2's file.
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / ".env.example").write_text(
        "# example env\n"
        "HOME_AI_DATA=~/home-ai\n"
        "TZ=UTC\n"
        "HA_TOKEN=\n"
    )
    root = tmp_path / "root"
    assert not root.exists()

    first = _make(cwd, "init", f"HOME_AI_DATA={root}", environ=_environ_without("HOME_AI_DATA"))
    assert first.returncode == 0, first.stdout + first.stderr

    for name in DATA_DIRS:
        assert (root / name).is_dir(), f"{name} not created; stdout: {first.stdout}"
    env_file = root / ".env"
    assert env_file.is_file()
    lines = env_file.read_text().splitlines()
    assert f"HOME_AI_DATA={root}" in lines, lines
    assert sum(line.startswith("HOME_AI_DATA=") for line in lines) == 1
    assert "TZ=UTC" in lines, "other lines are copied through"
    assert "HA_TOKEN=" in lines

    modified = env_file.read_text() + "HA_TOKEN=secret-set-by-hand\n"
    env_file.write_text(modified)

    second = _make(cwd, "init", f"HOME_AI_DATA={root}", environ=_environ_without("HOME_AI_DATA"))
    assert second.returncode == 0, second.stdout + second.stderr
    assert env_file.read_text() == modified, "a second init must not touch an existing .env"


def test_make_init_fails_without_env_example(tmp_path):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    root = tmp_path / "root"

    result = _make(cwd, "init", f"HOME_AI_DATA={root}", environ=_environ_without("HOME_AI_DATA"))

    assert result.returncode != 0
    assert ".env.example" in result.stderr + result.stdout
    assert not (root / ".env").exists()


def test_make_init_example_without_home_ai_data_writes_no_env(tmp_path):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / ".env.example").write_text("TZ=UTC\n")
    root = tmp_path / "root"
    environ = _environ_without("HOME_AI_DATA")

    first = _make(cwd, "init", f"HOME_AI_DATA={root}", environ=environ)
    assert first.returncode != 0, first.stdout + first.stderr
    assert "HOME_AI_DATA=" in first.stderr, first.stderr
    assert not (root / ".env").exists(), "a failed init must not leave a partial .env behind"

    second = _make(cwd, "init", f"HOME_AI_DATA={root}", environ=environ)
    assert second.returncode != 0, "a retry must fail the same way, not pass on the leftover"


def test_make_n_up_uses_env_file_under_default_root(tmp_path):
    environ = _environ_without("HOME_AI_DATA")
    environ["HOME"] = str(tmp_path)

    result = _make(REPO, "-n", "up", environ=environ)

    assert result.returncode == 0, result.stdout + result.stderr
    expected = f"--env-file {tmp_path}/home-ai/.env up -d"
    assert any(expected in line for line in result.stdout.splitlines()), result.stdout


@pytest.mark.parametrize(
    ("target", "tail"),
    [("down", "down"), ("ps", "ps"), ("logs", "logs"), ("pull", "pull")],
)
def test_make_n_compose_verbs(tmp_path, target, tail):
    environ = _environ_without("HOME_AI_DATA")
    environ["HOME"] = str(tmp_path)

    result = _make(REPO, "-n", target, environ=environ)

    assert result.returncode == 0, result.stdout + result.stderr
    expected = f"docker compose --env-file {tmp_path}/home-ai/.env {tail}"
    assert any(line.strip() == expected for line in result.stdout.splitlines()), result.stdout


def test_make_n_ca_copies_root_certificate_and_prints_fingerprint(tmp_path):
    environ = _environ_without("HOME_AI_DATA")
    environ["HOME"] = str(tmp_path)
    root = f"{tmp_path}/home-ai"

    # `make -C` (and a nested make, as under `make test`) would add
    # "make[N]: Entering/Leaving directory" lines around the recipe.
    result = _make(REPO, "--no-print-directory", "-n", "ca", environ=environ)

    assert result.returncode == 0, result.stdout + result.stderr
    lines = [line.strip() for line in result.stdout.splitlines()]
    copy = (
        f"docker compose --env-file {root}/.env cp "
        f"caddy:/data/caddy/pki/authorities/local/root.crt {root}/caddy-root.crt"
    )
    fingerprint = f"openssl x509 -in {root}/caddy-root.crt -noout -fingerprint -sha256"
    assert lines == [copy, fingerprint], result.stdout
    assert ".key" not in result.stdout, "make ca must not touch a private key"


def test_make_n_test_and_gate_append_pytest_args(tmp_path):
    environ = _environ_without("HOME_AI_DATA")

    test = _make(REPO, "-n", "test", 'PYTEST_ARGS=-k harness', environ=environ)
    gate = _make(REPO, "-n", "gate", 'PYTEST_ARGS=-k v0', environ=environ)

    assert test.returncode == 0 and gate.returncode == 0
    assert '.venv/bin/pytest -m "not gate" -k harness' in test.stdout, test.stdout
    assert ".venv/bin/pytest -m gate -k v0" in gate.stdout, gate.stdout


def test_makefile_uses_bash():
    first_line = MAKEFILE.read_text().splitlines()[0]
    assert first_line == "SHELL := /bin/bash", first_line


# --- conftest: skip guard and fixtures --------------------------------------


def _fresh_suite(tmp_path: Path) -> Path:
    """A temp suite directory carrying a copy of the real tests/conftest.py."""
    suite = tmp_path / "suite"
    suite.mkdir()
    shutil.copy(CONFTEST, suite / "conftest.py")
    return suite


def test_skip_guard_fails_session(tmp_path):
    suite = _fresh_suite(tmp_path)
    (suite / "test_skipper.py").write_text(
        "import pytest\n\n\ndef test_skipped():\n    pytest.skip('deliberate skip')\n"
    )

    result = _run_pytest_in(suite, environ=_environ_without("PYTEST_ADDOPTS"))

    assert result.returncode != 0, result.stdout + result.stderr
    assert "SKIPS ARE FAILURES: 1 skipped" in result.stdout, result.stdout
    assert "1 skipped" in result.stdout


def test_skip_guard_line_stands_alone_when_quiet(tmp_path):
    suite = _fresh_suite(tmp_path)
    (suite / "test_skipper.py").write_text(
        "import pytest\n\n\ndef test_skipped():\n    pytest.skip('deliberate skip')\n"
    )

    result = _run_pytest_in(suite, "-qq", environ=_environ_without("PYTEST_ADDOPTS"))

    assert result.returncode != 0, result.stdout + result.stderr
    assert "SKIPS ARE FAILURES: 1 skipped" in result.stdout.splitlines(), result.stdout


def test_skip_guard_silent_without_skips(tmp_path):
    suite = _fresh_suite(tmp_path)
    (suite / "test_plain.py").write_text("def test_passes():\n    assert True\n")

    result = _run_pytest_in(suite, environ=_environ_without("PYTEST_ADDOPTS"))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "SKIPS ARE FAILURES" not in result.stdout, result.stdout
    assert "1 passed" in result.stdout


def test_env_and_data_root_fixtures(tmp_path):
    suite = _fresh_suite(tmp_path)
    root = tmp_path / "root"
    root.mkdir()
    (root / ".env").write_text("TZ=UTC\nWHISPER_MODEL=tiny-int8\n")
    (suite / "test_fixtures.py").write_text(
        "from pathlib import Path\n"
        "\n"
        "\n"
        "def test_env(env):\n"
        "    assert env['WHISPER_MODEL'] == 'tiny-int8'\n"
        f"    assert env.path == Path({str(root / '.env')!r})\n"
        "\n"
        "\n"
        "def test_data_root(data_root):\n"
        "    assert isinstance(data_root, Path)\n"
        f"    assert data_root == Path({str(root)!r})\n"
    )
    environ = _environ_without("PYTEST_ADDOPTS", "WHISPER_MODEL")
    environ["HOME_AI_DATA"] = str(root)

    result = _run_pytest_in(suite, environ=environ)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 passed" in result.stdout, result.stdout


def test_failing_test_taking_env_prints_no_value(tmp_path):
    suite = _fresh_suite(tmp_path)
    root = tmp_path / "root"
    root.mkdir()
    (root / ".env").write_text(
        f"TZ=UTC\nHA_TOKEN={FAKE_HA_TOKEN}\nANTHROPIC_API_KEY={FAKE_ANTHROPIC_API_KEY}\n"
    )
    (suite / "test_leaky.py").write_text(
        "def test_fails_holding_env(env):\n"
        "    held = env\n"
        "    assert held is None, held\n"
    )
    # A minimal environment: the real keys cannot reach the subprocess, and the
    # overlaid Env stays small enough that pytest's repr of it is not truncated.
    environ = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "HOME_AI_DATA": str(root)}

    result = _run_pytest_in(suite, "-l", "--tb=long", environ=environ)
    output = result.stdout + result.stderr

    assert result.returncode == 1, output
    assert "1 failed" in result.stdout, output
    # The frame's argument and local were rendered, so the check below is not vacuous.
    assert "HA_TOKEN" in output and "ANTHROPIC_API_KEY" in output, output
    for secret in FAKE_SECRETS:
        assert secret not in output, f"pytest printed {secret!r} for a failing test taking env"

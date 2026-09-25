"""Session fixtures and the skip guard.

A skipped test is a gate that never ran. Any session that reports a skip exits
non-zero on every machine, including CI; deselection (``-m``) is not a skip.
"""

from pathlib import Path

import pytest
from helpers import env as env_module


@pytest.fixture(scope="session")
def env() -> env_module.Env:
    """``${HOME_AI_DATA:-~/home-ai}/.env`` with ``os.environ`` overlaid."""
    return env_module.load_env()


@pytest.fixture(scope="session")
def data_root() -> Path:
    """``${HOME_AI_DATA:-~/home-ai}`` as a ``Path``."""
    return env_module.data_root()


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None:
        return
    skipped = reporter.stats.get("skipped", [])
    if not skipped:
        return
    # Under -qq the progress line is written without the reporter recording it,
    # so ensure_newline() is a no-op; the writer's own line width is the only
    # reliable signal that the cursor is mid-line.
    if reporter._tw.width_of_current_line:
        reporter.write("\n")
    reporter.write_line(f"SKIPS ARE FAILURES: {len(skipped)} skipped", red=True, bold=True)
    if session.exitstatus == 0:
        session.exitstatus = int(pytest.ExitCode.TESTS_FAILED)

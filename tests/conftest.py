from pathlib import Path
from typing import Callable, Dict, Iterator, Optional

import pytest

from oth.config import OthctlRuntimeConfig, set_config
from oth.libraries.output_hub import oh

BASE_SETTINGS: Dict[str, str] = {
    "OTHCTL_MACHINE": "minimal_machine",
    "OTHCTL_SCHEDULER_TYPE": "slurm",
    "OTHCTL_PATH_TO_TESTS": "/tmp/oth-tests",
    # keeps tests from reading a machine config file such as master.ini
    "OTHCTL_USE_CONFIG_FILE": "0",
    # SQLite is the default local database; make_config supplies its path
    "OTHCTL_DB_SQLITE_ENABLE": "1",
    "OTHCTL_DB_TF_ENABLE": "0",
}


@pytest.fixture
def make_config(tmp_path: Path) -> Iterator[Callable[..., OthctlRuntimeConfig]]:
    """Build a config from an explicit dict (never from os.environ) and
    install it as the process-wide config for the duration of the test."""

    def _make(settings: Optional[Dict[str, str]] = None) -> OthctlRuntimeConfig:
        defaults = {
            **BASE_SETTINGS,
            "OTHCTL_DB_SQLITE_PATH": str(tmp_path / "oth.sqlite"),
        }
        cfg = OthctlRuntimeConfig(environ={**defaults, **(settings or {})})
        set_config(cfg)
        return cfg

    yield _make
    set_config(None)


@pytest.fixture(autouse=True)
def default_config(make_config) -> None:
    """Every test starts with a minimal, environment-independent config."""
    make_config()


@pytest.fixture(autouse=True)
def restore_output_hub() -> Iterator[None]:
    """Every test gets the global output hub back as it found it.

    Autouse fixtures are set up first and so torn down last, after the stream
    capture of a test (``capsys``) has ended. The console handler that
    ``configure`` recreates here therefore writes to pytest's stream and not
    to a closed capture. Keep this fixture autouse."""
    saved = {
        "log_file": oh.log_file,
        "console_log_level": oh.console_log_level,
        "file_log_level": oh.file_log_level,
        "output_level": oh.output_level,
    }
    yield
    oh.configure(**saved)

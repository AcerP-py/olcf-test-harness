"""The shell text that lets a batch job run the harness's job commands.

A job has to find the same interpreter, the same ``oth`` package, the same
config file and the same databases as the harness that submitted it. The config
file is passed by its absolute path. The settings that the job commands depend
on may have come from the environment or an override and not from the file, so
they are spelled out too. Nothing depends on what the scheduler exports to the
job. The text contains no backslashes, because the legacy templates substitute
it with ``re.sub``.
"""

import shlex
import sys
from pathlib import Path
from typing import Dict, Optional

from oth.config import OthctlRuntimeConfig, get_config


def command_prefix(cfg: Optional[OthctlRuntimeConfig] = None) -> str:
    """Environment assignments and the interpreter, ready for ``-m module``."""
    cfg = cfg or get_config()
    settings: Dict[str, str] = {
        # The job reads the config file the harness used, found by absolute path
        "OTHCTL_USE_CONFIG_FILE": str(cfg.use_config),
        "OTHCTL_SCHEDULER_TYPE": str(cfg.scheduler_type),
        "OTHCTL_PATH_TO_TESTS": str(Path(str(cfg.path_to_tests)).absolute()),
        "OTHCTL_PATH_TO_RUN_ARCHIVE": str(
            Path(str(cfg.path_to_run_archive)).absolute()
        ),
        "OTHCTL_DB_SQLITE_ENABLE": str(cfg.db_sqlite_enable),
        "OTHCTL_DB_SQLITE_PATH": str(Path(str(cfg.db_sqlite_path)).absolute()),
        "OTHCTL_DB_TF_ENABLE": str(cfg.db_tf_enable),
        "OTHCTL_DB_TF_PATH": str(Path(str(cfg.db_tf_path)).absolute()),
    }
    if cfg.use_config == "1" and cfg.config is not None:
        settings["OTHCTL_CONFIG_FILE"] = str(Path(cfg.config).absolute())
    parts = [
        # The harness directory holds the oth package; keep any existing path
        f"PYTHONPATH={shlex.quote(str(cfg.harness_dir))}${{PYTHONPATH:+:$PYTHONPATH}}"
    ]
    parts += [f"{name}={shlex.quote(value)}" for name, value in settings.items()]
    parts.append(shlex.quote(sys.executable))
    return " ".join(parts)


def event_command(run_id: str, name: str, state: str, prefix: str) -> str:
    return f"{prefix} -m oth.job.event --run-id {run_id} --name {name} --state {state}"


def log_execute_start(run_id: str, prefix: str) -> str:
    return event_command(run_id, "EXECUTE", "STARTED", prefix)


def log_execute_end(run_id: str, prefix: str) -> str:
    """A bash function that logs the end of the execution, followed by a call to
    it, so that the template supplies the exit code: ``{{ log_execute_end }} $rc``.

    The state follows the exit code. Without an argument the exit status of the
    previous command is used, which is saved before the function is defined
    because defining it resets ``$?``. A code that is not a number is a failure.
    """
    return "\n".join(
        [
            "__log_execute_previous_status=$?",
            "__log_execute_end() {",
            """    local rc="${1:-$__log_execute_previous_status}" state=COMPLETED details='{"exit_code": null}'""",
            '    case "$rc" in',
            "        *[!0-9]*) state=FAILED ;;",
            """        *) details='{"exit_code": '"$rc"'}'; [ "$rc" -eq 0 ] || state=FAILED ;;""",
            "    esac",
            f"    {prefix} -m oth.job.event --run-id {run_id} --name EXECUTE"
            """ --state "$state" --details "$details" || true""",
            "}",
            "__log_execute_end",
        ]
    )


def check_run_command(run_id: str, prefix: str) -> str:
    return f"{prefix} -m oth.job.check --run-id {run_id}"

import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

import pytest

from oth.db import EventName, EventState, Run, get_db_hub, set_db_hub
from oth.job import check as check_job
from oth.job import event as event_job
from oth.libraries import job_commands
from oth.libraries.check_run import check_run, parse_metrics

RUN_ID = "0197c0a2-7d3e-7000-8000-0123456789ab"


@pytest.fixture(autouse=True)
def reset_hub():
    set_db_hub(None)
    yield
    set_db_hub(None)


@pytest.fixture
def job_environment(monkeypatch, tmp_path) -> None:
    """The environment that the command prefix gives a job."""
    for name, value in {
        "OTHCTL_USE_CONFIG_FILE": "0",
        "OTHCTL_DB_SQLITE_ENABLE": "1",
        "OTHCTL_DB_SQLITE_PATH": str(tmp_path / "oth.sqlite"),
        "OTHCTL_DB_TF_ENABLE": "0",
    }.items():
        monkeypatch.setenv(name, value)


def test_prefix_names_interpreter_and_databases(make_config, tmp_path) -> None:
    cfg = make_config(
        {
            "OTHCTL_DB_TF_ENABLE": "1",
            "OTHCTL_DB_TF_PATH": str(tmp_path / "tf"),
            "OTHCTL_DB_SQLITE_PATH": str(tmp_path / "a b" / "oth.sqlite"),
        }
    )
    prefix = job_commands.command_prefix(cfg)
    assert prefix.endswith(sys.executable)
    assert str(cfg.harness_dir) in prefix
    # the run's scheduler and paths are in the database
    for name in ("SCHEDULER_TYPE", "PATH_TO_TESTS", "PATH_TO_RUN_ARCHIVE"):
        assert f"OTHCTL_{name}" not in prefix
    assert "OTHCTL_LOG_LEVEL=WARNING" in prefix
    assert "OTHCTL_DB_TF_ENABLE=1" in prefix
    assert f"OTHCTL_DB_TF_PATH={tmp_path / 'tf'}" in prefix
    # a path with a space is quoted for the shell
    assert f"OTHCTL_DB_SQLITE_PATH='{tmp_path / 'a b' / 'oth.sqlite'}'" in prefix
    # the config file is not read here: it is turned off, so none is passed
    assert "OTHCTL_USE_CONFIG_FILE=0" in prefix
    assert "OTHCTL_CONFIG_FILE" not in prefix


def test_prefix_never_passes_the_config_file(tmp_path, monkeypatch) -> None:
    from oth.config import OthctlRuntimeConfig

    config_file = tmp_path / "machine.ini"
    config_file.write_text("[settings]\nscheduler_type = slurm\n")
    monkeypatch.chdir(tmp_path)
    cfg = OthctlRuntimeConfig(
        environ={"OTHCTL_DB_SQLITE_PATH": str(tmp_path / "oth.sqlite")},
        config_file="machine.ini",
    )
    prefix = job_commands.command_prefix(cfg)
    assert "OTHCTL_CONFIG_FILE" not in prefix
    assert "OTHCTL_USE_CONFIG_FILE=0" in prefix


def test_job_command_text_has_no_backslashes(make_config) -> None:
    # The legacy templates substitute the text with re.sub
    prefix = job_commands.command_prefix()
    assert "\\" not in job_commands.log_execute_end(RUN_ID, prefix)
    assert "\\" not in job_commands.log_execute_start(RUN_ID, prefix)


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(
    "previous, arguments, state, details",
    [
        ("true", "0", "COMPLETED", '{"exit_code": 0}'),
        ("true", "3", "FAILED", '{"exit_code": 3}'),
        # without an argument the status of the previous command is used
        ("true", "", "COMPLETED", '{"exit_code": 0}'),
        ("(exit 4)", "", "FAILED", '{"exit_code": 4}'),
        ("true", "oops", "FAILED", '{"exit_code": null}'),
    ],
)
def test_log_execute_end_function(
    previous: str, arguments: str, state: str, details: str
) -> None:
    # printf stands in for the interpreter: it shows the arguments of the event
    function = job_commands.log_execute_end(RUN_ID, "printf '%s\\n'")
    output = subprocess.check_output(
        ["bash", "-c", f"{previous}\n{function} {arguments}"], universal_newlines=True
    )
    lines: List[str] = output.splitlines()
    # With no argument the function is called once by the rendered text itself
    assert lines[lines.index("--state") + 1] == state
    assert lines[lines.index("--details") + 1] == details
    assert lines[lines.index("--run-id") + 1] == RUN_ID


def make_run(
    tmp_path: Path,
    check_script: str,
    metrics: str = "",
    archive_root: Optional[Path] = None,
) -> Run:
    app_dir = tmp_path / "tests" / "app"
    scripts = app_dir / "test" / "Scripts"
    archive_app = (archive_root / "app") if archive_root else app_dir
    run_dir = archive_app / "test" / "Run_Archive" / RUN_ID
    (run_dir / "LogFiles").mkdir(parents=True)
    scripts.mkdir(parents=True)
    (scripts / "rgt_test_input.ini").write_text(
        "[Replacements]\n"
        "batch_filename = run.sh\nbuild_cmd = build.sh\ncheck_cmd = check.sh\n"
        "job_name = j\nnodes = 1\nreport_cmd = report.sh\n"
    )
    for name, body in (("check.sh", check_script), ("report.sh", "touch reported")):
        script = scripts / name
        script.write_text(f"#!/bin/sh\n{body}\n")
        script.chmod(0o755)
    if metrics:
        (run_dir / "metrics.txt").write_text(metrics)
    run = Run(
        "app",
        "test",
        app_dir / "test",
        run_dir,
        "/build",
        "user",
        "host",
        "machine",
        run_id=RUN_ID,
    )
    get_db_hub().log_run(run)
    return run


def event_states(name: EventName) -> List[EventState]:
    events = get_db_hub().get_events(RUN_ID)
    return [e.state for e in events if e.name is name]


def test_event_logs_state_and_details(job_environment, tmp_path) -> None:
    make_run(tmp_path, "exit 0")
    status = event_job.main(
        [
            "--run-id", RUN_ID, "--name", "EXECUTE", "--state", "FAILED",
            "--details", '{"exit_code": 3}',
        ]
    )  # fmt: skip
    assert status == 0
    event = get_db_hub().get_event(RUN_ID, EventName.EXECUTE, EventState.FAILED)
    assert event is not None and event.details == {"exit_code": 3}


@pytest.mark.parametrize("details", ["{", "[1]", "3"])
def test_event_rejects_details_that_are_not_a_json_object(
    job_environment, tmp_path, details: str
) -> None:
    make_run(tmp_path, "exit 0")
    with pytest.raises(SystemExit):
        event_job.main(
            ["--run-id", RUN_ID, "--name", "EXECUTE", "--state", "STARTED",
             "--details", details]
        )  # fmt: skip
    assert get_db_hub().get_events(RUN_ID) == []


def test_check_passes_and_logs_events_and_metrics(job_environment, tmp_path) -> None:
    run = make_run(
        tmp_path, "exit 0", "# a comment\nspeed = 2.5\nnodes used=4\nnote = ok\n"
    )
    assert check_job.main(["--run-id", RUN_ID]) == 0
    assert event_states(EventName.CHECK) == [EventState.STARTED, EventState.COMPLETED]
    assert (run.path_to_run / "output_check.txt").is_file()
    assert (run.path_to_run / "output_report.txt").is_file()
    metrics = get_db_hub().get_metrics(RUN_ID)
    assert metrics is not None
    assert metrics.metrics == {"speed": 2.5, "nodes_used": 4, "note": "ok"}


def test_check_finds_a_run_archive_outside_the_tests(make_config, tmp_path) -> None:
    archive_root = tmp_path / "archives"
    run = make_run(tmp_path, "exit 0", archive_root=archive_root)
    assert check_run(RUN_ID) == 0
    assert (run.path_to_run / "output_check.txt").is_file()
    assert (run.path_to_run / "LogFiles" / "application_logfile.txt").is_file()
    assert not (tmp_path / "tests" / "app" / "test" / "Run_Archive").exists()


def test_check_failure_is_logged(make_config, tmp_path) -> None:
    make_run(tmp_path, "exit 5")
    assert check_run(RUN_ID) == 5
    assert event_states(EventName.CHECK) == [EventState.STARTED, EventState.FAILED]
    assert get_db_hub().get_metrics(RUN_ID) is None


def test_check_of_unknown_run(make_config) -> None:
    assert check_run(RUN_ID) == 1


def test_parse_metrics_skips_bad_lines(tmp_path) -> None:
    path = tmp_path / "metrics.txt"
    path.write_text("a = 1\n= 2\nb =\nc = 1 = 2\nd = text\n")
    assert parse_metrics(path) == {"a": 1, "d": "text"}
    assert parse_metrics(tmp_path / "missing.txt") == {}


@pytest.mark.parametrize("module", [event_job, check_job])
def test_run_id_must_be_a_uuid(module) -> None:
    arguments = ["--run-id", "not-a-uuid"]
    if module is event_job:
        arguments += ["--name", "EXECUTE", "--state", "STARTED"]
    with pytest.raises(SystemExit) as exit_info:
        module.main(arguments)
    assert exit_info.value.code == 2


def test_event_commands_can_name_the_run_archive() -> None:
    start = job_commands.log_execute_start(RUN_ID, "py", "/a b/run")
    assert start.endswith("--state STARTED --path-to-run '/a b/run'")
    end = job_commands.log_execute_end(RUN_ID, "py", "/a b/run")
    assert "--path-to-run '/a b/run' || true" in end
    assert "--path-to-run" not in job_commands.log_execute_start(RUN_ID, "py")


def test_event_job_writes_the_event_file_without_the_run_in_the_database(
    job_environment, tmp_path
) -> None:
    run_dir = tmp_path / "run"
    assert event_job.main(
        ["--run-id", RUN_ID, "--name", "EXECUTE", "--state", "STARTED",
         "--path-to-run", str(run_dir)]
    ) == 0  # fmt: skip
    assert (run_dir / "events" / "EXECUTE_STARTED.json").is_file()


def test_prefix_leaves_out_a_disabled_backend_and_unset_levels(make_config) -> None:
    cfg = make_config()
    cfg.db_tf_path = None
    cfg.console_log_level = None
    prefix = job_commands.command_prefix(cfg)
    assert "OTHCTL_DB_TF_PATH" not in prefix
    assert "OTHCTL_CONSOLE_LOG_LEVEL" not in prefix
    assert "OTHCTL_DB_SQLITE_PATH" in prefix

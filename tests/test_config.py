import os

import pytest

from oth.config import (
    RUN,
    TESTS,
    ConfigError,
    OthctlRuntimeConfig,
    get_config,
    get_from_environ,
    init_config,
    set_config,
)

ENV = {
    "OTHCTL_MACHINE": "m",
    "OTHCTL_SCHEDULER_TYPE": "slurm",
    "OTHCTL_PATH_TO_TESTS": "/tests",
}
NO_FILE = {**ENV, "OTHCTL_USE_CONFIG_FILE": "0"}


def make(settings=None, **kwargs) -> OthctlRuntimeConfig:
    return OthctlRuntimeConfig(environ={**NO_FILE, **(settings or {})}, **kwargs)


# ---------------------------------------------------------------------------
# get_from_environ
# ---------------------------------------------------------------------------


def test_get_from_environ():
    assert get_from_environ("X", environ={}) is None
    assert get_from_environ("X", default="d", environ={}) == "d"
    assert get_from_environ("X", default="d", environ={"X": "v"}) == "v"
    assert get_from_environ("X", regex=r"^[0-1]$", environ={"X": "1"}) == "1"

    with pytest.raises(ValueError, match="X"):
        get_from_environ("X", required=True, environ={})
    with pytest.raises(ValueError, match="X"):
        get_from_environ("X", regex=r"^[0-1]$", environ={"X": "2"})


def test_get_from_environ_reads_os_environ_by_default(monkeypatch):
    monkeypatch.setenv("TEST_ENVVAR", "pytest")
    assert get_from_environ("TEST_ENVVAR") == "pytest"


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


DB_ENV = {"OTHCTL_USE_CONFIG_FILE": "0", "OTHCTL_DB_SQLITE_PATH": "/db/x.sqlite"}


def test_loading_needs_no_scheduler_or_tests_path():
    cfg = OthctlRuntimeConfig(environ=DB_ENV)
    assert cfg.scheduler_type is None and cfg.path_to_tests is None


def test_database_profile_needs_only_the_database():
    cfg = init_config(environ=DB_ENV)
    assert cfg.db_sqlite_path == "/db/x.sqlite"


def test_database_path_needs_explicit_path_or_tests_path():
    env = {"OTHCTL_USE_CONFIG_FILE": "0"}
    with pytest.raises(ConfigError, match="OTHCTL_DB_SQLITE_PATH"):
        init_config(environ=env)
    init_config(environ={**env, "OTHCTL_PATH_TO_TESTS": "/tests"})


def test_profiles_list_everything_missing():
    with pytest.raises(ConfigError) as e:
        init_config(environ=DB_ENV, required=RUN)
    assert "OTHCTL_PATH_TO_TESTS" in str(e.value)
    assert "OTHCTL_SCHEDULER_TYPE" in str(e.value)
    with pytest.raises(ConfigError, match="OTHCTL_PATH_TO_TESTS"):
        init_config(environ=DB_ENV, required=TESTS)
    init_config(
        environ={
            **DB_ENV,
            "OTHCTL_PATH_TO_TESTS": "/t",
            "OTHCTL_SCHEDULER_TYPE": "slurm",
        },
        required=RUN,
    )


@pytest.mark.parametrize(
    "setting",
    [
        {"OTHCTL_MACHINE": "bad name"},
        {"OTHCTL_LOG_LEVEL": "LOUD"},
        {"OTHCTL_OUTPUT_LEVEL": "VVVV"},
        {"OTHCTL_KAFKA_DISABLE": "2"},
        {"OTHCTL_LSF_SUBMIT_AS_STDIN": "yes"},
    ],
)
def test_invalid_values_are_rejected(setting):
    with pytest.raises(ValueError):
        make(setting)


def test_defaults():
    cfg = make()
    assert cfg.machine_type == "linux_x86_64"
    assert cfg.log_level == "WARNING"
    assert cfg.output_level == ""
    assert cfg.type_of_repository == "git"
    assert cfg.git_data_transfer_protocol == "ssh"
    assert cfg.git_machine_name == "master"
    assert cfg.influxdb_precision == "ns"
    assert cfg.kafka_disable == "0"
    assert cfg.db_sqlite_enable == "1"
    assert cfg.db_tf_enable == "0"
    # LSF compares this flag as a string
    assert cfg.lsf_submit_as_stdin == "0"
    for unset in (
        "batch_queue",
        "project_id",
        "acct_id",
        "git_reps_branch",
        "kafka_uri",
        "kafka_db_uri",
    ):
        assert getattr(cfg, unset) is None


def test_database_paths_default_to_the_tests_directory():
    cfg = make({"OTHCTL_DB_TF_ENABLE": "1"})
    assert cfg.db_sqlite_path == "/tests/sqlite.db"
    assert cfg.db_tf_path == "/tests/tf.db"


def test_at_least_one_local_database_must_be_enabled():
    with pytest.raises(ValueError, match="at least one local database"):
        make({"OTHCTL_DB_SQLITE_ENABLE": "0", "OTHCTL_DB_TF_ENABLE": "0"})


SETTINGS = {
    "db_sqlite_path": "custom.sqlite",
    "db_tf_path": "custom-tf.db",
    "kafka_db_uri": "db1;db2",
    "acct_id": "acct",
    "git_machine_name": "from_source",
    "git_app_parent_dir": "parent",
    "git_reps_branch": "dev",
}


@pytest.mark.parametrize("source", ["environ", "file"])
def test_values_come_from_environ_and_config_file(source, tmp_path):
    if source == "environ":
        cfg = make({"OTHCTL_" + k.upper(): v for k, v in SETTINGS.items()})
    else:
        ini = tmp_path / "m.ini"
        ini.write_text("[s]\n" + "".join(f"{k} = {v}\n" for k, v in SETTINGS.items()))
        cfg = OthctlRuntimeConfig(environ=ENV, config_file=str(ini))

    for name, value in SETTINGS.items():
        assert getattr(cfg, name) == value


def test_precedence(tmp_path):
    ini = tmp_path / "m.ini"
    ini.write_text("[s]\nbatch_queue = file\nproject_id = file\nsubmit_queue = file\n")
    cfg = OthctlRuntimeConfig(
        environ={
            **ENV,
            "OTHCTL_PROJECT_ID": "env",
            "OTHCTL_SUBMIT_QUEUE": "env",
        },
        config_file=str(ini),
        overrides={"OTHCTL_SUBMIT_QUEUE": "override", "OTHCTL_SUBMIT_ACCT": None},
    )
    assert cfg.batch_queue == "file"
    assert cfg.project_id == "env"  # environment beats the file
    assert cfg.submit_queue == "override"  # override beats both
    assert cfg.submit_acct is None  # a None override is ignored


def test_percent_in_config_file_value(tmp_path):
    ini = tmp_path / "m.ini"
    ini.write_text("[s]\nsubmit_args = --mem=100%\n")
    cfg = OthctlRuntimeConfig(environ=ENV, config_file=str(ini))
    assert cfg.submit_args == "--mem=100%"


def test_config_file_can_be_disabled(tmp_path):
    ini = tmp_path / "m.ini"
    ini.write_text("[s]\nbatch_queue = fromfile\n")
    cfg = make({"OTHCTL_CONFIG_FILE": str(ini)})
    assert cfg.batch_queue is None


def test_config_file_found_by_machine_name_in_cwd(tmp_path, monkeypatch):
    (tmp_path / "mymachine.ini").write_text("[s]\nbatch_queue = q\n")
    monkeypatch.chdir(tmp_path)
    cfg = OthctlRuntimeConfig(environ={**ENV, "OTHCTL_MACHINE": "mymachine"})
    assert cfg.batch_queue == "q"


def test_missing_config_file(tmp_path):
    with pytest.raises(NameError, match=r"nope\.ini"):
        OthctlRuntimeConfig(environ=ENV, config_file=str(tmp_path / "nope.ini"))


# ---------------------------------------------------------------------------
# Process-wide config
# ---------------------------------------------------------------------------


def test_init_config_installs_process_wide_config(tmp_path):
    ini = tmp_path / "m.ini"
    ini.write_text("[s]\nbatch_queue = q\n")
    before = dict(os.environ)

    cfg = init_config(
        config_file=str(ini),
        environ=ENV,
        overrides={"OTHCTL_SUBMIT_QUEUE": "cli"},
    )

    assert get_config() is cfg
    assert (cfg.batch_queue, cfg.submit_queue) == ("q", "cli")

    cfg.set_config_override("batch_queue", "new")
    assert cfg.batch_queue == "new"
    assert dict(os.environ) == before  # the config never writes os.environ


def test_get_config_requires_initialization():
    set_config(None)
    with pytest.raises(RuntimeError, match="init_config"):
        get_config()


def test_run_archive_defaults_to_the_tests_path():
    assert make().path_to_run_archive == "/tests"
    cfg = make({"OTHCTL_PATH_TO_RUN_ARCHIVE": "/archives"})
    assert cfg.path_to_run_archive == "/archives"

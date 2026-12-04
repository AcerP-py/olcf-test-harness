import sqlite3
from hashlib import sha256
from pathlib import Path
from typing import List

import pytest

import oth.db as oth_db
from oth.db import DBHub, get_db_hub, set_db_hub
from oth.db.schema import (
    DatabaseBackend,
    Event,
    EventName,
    EventState,
    Metrics,
    Run,
)
from oth.db.sqlite import SQLiteDatabase
from oth.db.text_file import TextFileDatabase


@pytest.fixture
def both(tmp_path: Path, make_config) -> None:
    make_config(
        {
            "OTHCTL_DB_TF_ENABLE": "1",
            "OTHCTL_DB_TF_PATH": str(tmp_path / "tf"),
            "OTHCTL_DB_SQLITE_ENABLE": "1",
            "OTHCTL_DB_SQLITE_PATH": str(tmp_path / "oth.sqlite"),
        }
    )


@pytest.fixture(autouse=True)
def reset_hub():
    set_db_hub(None)
    yield
    set_db_hub(None)


class FailingBackend(DatabaseBackend):
    def __init__(self, error: Exception):
        self.error = error
        self.calls: List[str] = []

    def log_run(self, run: Run) -> None:
        self.calls.append("run")
        raise self.error

    def log_event(self, event: Event) -> None:
        self.calls.append("event")
        raise self.error

    def log_metrics(self, metrics: Metrics) -> None:
        self.calls.append("metrics")
        raise self.error


def backend_types(hub: DBHub) -> list:
    return [type(b) for b in hub.db_backends]


def test_backends_follow_the_config(make_config, tmp_path: Path) -> None:
    make_config(
        {
            "OTHCTL_DB_TF_ENABLE": "0",
            "OTHCTL_DB_SQLITE_ENABLE": "1",
            "OTHCTL_DB_SQLITE_PATH": str(tmp_path / "a.sqlite"),
        }
    )
    assert backend_types(DBHub()) == [SQLiteDatabase]

    make_config(
        {
            "OTHCTL_DB_TF_ENABLE": "1",
            "OTHCTL_DB_TF_PATH": str(tmp_path / "tf"),
            "OTHCTL_DB_SQLITE_ENABLE": "0",
        }
    )
    assert backend_types(DBHub()) == [TextFileDatabase]


def test_all_enabled_backends_are_created(both) -> None:
    assert backend_types(DBHub()) == [SQLiteDatabase, TextFileDatabase]


def test_records_reach_every_backend(both, tmp_path: Path) -> None:
    hub = DBHub()
    run = Run("app", "test", "/src", "/run", "/build", "user", "host", "machine")
    hub.log_run(run)
    hub.log_event(Event(run.run_id, EventName.BUILD, EventState.STARTED))
    hub.log_metrics(Metrics(run.run_id, {"a": 1}))

    run_id = str(run.run_id)
    prefix = sha256(run_id.encode("utf-8")).hexdigest()[:2]
    run_dir = tmp_path / "tf" / "__records__" / prefix / run_id
    assert (run_dir / "info.json").is_file()
    assert (run_dir / "events" / "BUILD" / "STARTED.json").is_file()
    assert (run_dir / "metrics.json").is_file()

    conn = sqlite3.connect(str(tmp_path / "oth.sqlite"))
    try:
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM metrics").fetchone()[0] == 1
    finally:
        conn.close()


def test_failing_backend_does_not_stop_the_others(both, caplog) -> None:
    hub = DBHub()
    failing = FailingBackend(OSError("disk on fire"))
    hub.db_backends.insert(0, failing)
    run = Run("app", "test", "/src", "/run", "/build", "user", "host", "machine")

    hub.log_run(run)

    assert failing.calls == ["run"]
    assert "FailingBackend: failed to write to 'runs': disk on fire" in caplog.text
    for backend in hub.db_backends[1:]:
        stored = backend.get_run(run.run_id)
        assert stored is not None
        assert stored.as_dict() == run.as_dict()


def test_failure_is_logged_for_every_stream(both, caplog) -> None:
    hub = DBHub()
    failing = FailingBackend(OSError("disk on fire"))
    hub.db_backends = [failing]
    run = Run("app", "test", "/src", "/run", "/build", "user", "host", "machine")
    hub.log_run(run)
    hub.log_event(Event(run.run_id, EventName.BUILD, EventState.STARTED))
    hub.log_metrics(Metrics(run.run_id, {}))
    assert failing.calls == ["run", "event", "metrics"]
    for stream in ("runs", "events", "metrics"):
        assert (
            f"FailingBackend: failed to write to {stream!r}: disk on fire"
            in caplog.text
        )


def test_unexpected_write_error_propagates(both) -> None:
    hub = DBHub()
    hub.db_backends.insert(0, FailingBackend(RuntimeError("boom")))
    run = Run("app", "test", "/src", "/run", "/build", "user", "host", "machine")
    with pytest.raises(RuntimeError, match="boom"):
        hub.log_run(run)
    assert hub.get_run(run.run_id) is None


def test_run_reads_prefer_sqlite_and_fall_back_to_text_file(both) -> None:
    hub = DBHub()
    sqlite, text_file = hub.db_backends
    run = Run("from-text", "test", "/src", "/run", "/build", "user", "host", "machine")
    text_file.log_run(run)
    stored = hub.get_run(run.run_id)
    assert stored is not None
    assert stored.application == "from-text"

    sqlite.log_run(
        Run(
            "from-sqlite",
            "test",
            "/src",
            "/run",
            "/build",
            "user",
            "host",
            "machine",
            run_id=run.run_id,
        )
    )
    stored = hub.get_run(run.run_id)
    assert stored is not None
    assert stored.application == "from-sqlite"


def test_filtered_run_query_falls_back_after_a_read_error(
    both, monkeypatch, caplog
) -> None:
    hub = DBHub()
    sqlite, text_file = hub.db_backends
    matching = Run(
        "app",
        "smoke",
        "/src",
        "/run",
        "/build",
        "user",
        "host",
        "machine",
        time_utc="2026-01-01T01:00:00Z",
    )
    text_file.log_run(matching)
    text_file.log_run(
        Run(
            "app",
            "gpu",
            "/src",
            "/run",
            "/build",
            "user",
            "host",
            "machine",
            time_utc=matching.time_utc,
        )
    )
    text_file.log_run(
        Run(
            "app",
            "smoke",
            "/src",
            "/run",
            "/build",
            "user",
            "host",
            "machine",
            time_utc="2026-01-01T02:00:00Z",
        )
    )

    def fail_query(**kwargs):
        raise OSError("cannot read SQLite")

    monkeypatch.setattr(sqlite, "get_runs", fail_query)
    runs = hub.get_runs(
        start=matching.time_utc,
        end=matching.time_utc,
        application="app",
        test="smoke",
        limit=1,
    )
    assert [run.as_dict() for run in runs] == [matching.as_dict()]
    assert "SQLiteDatabase: failed to read runs: cannot read SQLite" in caplog.text


def test_get_db_hub_is_created_once(both) -> None:
    assert get_db_hub() is get_db_hub()


def test_set_db_hub_installs_and_clears(both) -> None:
    first = get_db_hub()
    set_db_hub(None)
    assert get_db_hub() is not first

    replacement = DBHub()
    set_db_hub(replacement)
    assert get_db_hub() is replacement


def test_importing_the_package_does_not_create_a_hub() -> None:
    assert oth_db._hub is None

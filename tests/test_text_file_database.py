import json
from datetime import timedelta, timezone
from hashlib import sha256
from pathlib import Path

import pytest

from oth.db.schema import (
    DatabaseCorruptedRecordError,
    DatabaseDuplicateRecordError,
    DatabaseRunNotFoundError,
    Event,
    EventName,
    EventState,
    Metrics,
    Run,
)
from oth.db.text_file import TextFileDatabase


@pytest.fixture
def db(tmp_path: Path, make_config) -> TextFileDatabase:
    make_config({"OTHCTL_DB_TF_PATH": str(tmp_path / "db")})
    return TextFileDatabase()


@pytest.fixture
def run(db: TextFileDatabase) -> Run:
    r = Run("app", "test", "/src", "/run", "/build", "user", "host", "machine")
    db.log_run(r)
    return r


def record_dict(record):
    assert record is not None
    return record.as_dict()


def record_dicts(records):
    return [record.as_dict() for record in records]


def run_directory(db: TextFileDatabase, run: Run) -> Path:
    run_id = str(run.run_id)
    prefix = sha256(run_id.encode("utf-8")).hexdigest()[:2]
    return db.path / "__records__" / prefix / run_id


def test_path_from_config(tmp_path: Path, make_config) -> None:
    make_config({"OTHCTL_DB_TF_PATH": str(tmp_path / "cfg")})
    assert TextFileDatabase().path == tmp_path / "cfg"


def test_version_marker_is_created_once(db: TextFileDatabase) -> None:
    assert [p.name for p in db.path.glob("VERSION*")] == ["VERSION_1"]
    assert (db.path / "VERSION_1").read_text() == ""
    TextFileDatabase()  # reopening an existing database is fine
    assert [p.name for p in db.path.glob("VERSION*")] == ["VERSION_1"]


def test_version_mismatch(tmp_path: Path, make_config) -> None:
    (tmp_path / "VERSION_999").touch()
    make_config({"OTHCTL_DB_TF_PATH": str(tmp_path)})
    with pytest.raises(ValueError, match="999"):
        TextFileDatabase()


def test_log_run_layout(db: TextFileDatabase, run: Run) -> None:
    info = json.loads((run_directory(db, run) / "info.json").read_text())
    assert info == run.as_dict()


def test_duplicate_run(db: TextFileDatabase, run: Run) -> None:
    with pytest.raises(DatabaseDuplicateRecordError):
        db.log_run(run)


def test_run_retry_after_crash_between_mkdir_and_info(db: TextFileDatabase) -> None:
    r = Run("app", "test", "/src", "/run", "/build", "user", "host", "machine")
    run_directory(db, r).mkdir(parents=True)
    db.log_run(r)
    assert (run_directory(db, r) / "info.json").is_file()


def test_log_event(db: TextFileDatabase, run: Run) -> None:
    e = Event(run.run_id, EventName.BUILD, EventState.STARTED)
    db.log_event(e)
    path = run_directory(db, run) / "events" / "BUILD" / "STARTED.json"
    # The file holds the entire record
    assert json.loads(path.read_text()) == e.as_dict()


def test_event_transitions_are_separate_files(db: TextFileDatabase, run: Run) -> None:
    db.log_event(Event(run.run_id, EventName.BUILD, EventState.STARTED))
    db.log_event(Event(run.run_id, EventName.BUILD, EventState.COMPLETED))
    events = run_directory(db, run) / "events" / "BUILD"
    assert sorted(p.name for p in events.iterdir()) == [
        "COMPLETED.json",
        "STARTED.json",
    ]


def test_duplicate_event_does_not_block_other_records(
    db: TextFileDatabase, run: Run
) -> None:
    e = Event(run.run_id, EventName.BUILD, EventState.STARTED)
    db.log_event(e)
    with pytest.raises(DatabaseDuplicateRecordError):
        db.log_event(e)
    db.log_event(Event(run.run_id, EventName.BUILD, EventState.COMPLETED))
    db.log_metrics(Metrics(run.run_id, {"a": 1}))


def test_event_for_unknown_run(db: TextFileDatabase) -> None:
    e = Event(
        Run("a", "t", "/s", "/r", "/build", "user", "host", "machine").run_id,
        EventName.BUILD,
        EventState.STARTED,
    )
    with pytest.raises(DatabaseRunNotFoundError):
        db.log_event(e)
    assert not any(p.is_dir() for p in db.path.iterdir())


def test_metrics(db: TextFileDatabase, run: Run) -> None:
    m = Metrics(run.run_id, {"duration_seconds": 42.7})
    db.log_metrics(m)
    data = json.loads((run_directory(db, run) / "metrics.json").read_text())
    assert data == m.as_dict()


def test_duplicate_metrics_leave_original_untouched(
    db: TextFileDatabase, run: Run
) -> None:
    db.log_metrics(Metrics(run.run_id, {"a": 1}))
    path = run_directory(db, run) / "metrics.json"
    original = path.read_text()
    with pytest.raises(DatabaseDuplicateRecordError):
        db.log_metrics(Metrics(run.run_id, {"a": 2}))
    assert path.read_text() == original


def test_get_run_round_trip(db: TextFileDatabase, run: Run) -> None:
    assert record_dict(db.get_run(run.run_id)) == run.as_dict()
    assert record_dict(db.get_run(str(run.run_id))) == run.as_dict()


def test_get_runs_filters_orders_and_limits(db: TextFileDatabase) -> None:
    older = Run(
        "app",
        "one",
        "/src",
        "/run",
        "/build",
        "user",
        "host",
        "machine",
        time_utc="2026-01-01T00:00:00Z",
    )
    newest = Run(
        "app",
        "two",
        "/src",
        "/run",
        "/build",
        "user",
        "host",
        "machine",
        time_utc="2026-01-03T00:00:00Z",
    )
    middle = Run(
        "other",
        "one",
        "/src",
        "/run",
        "/build",
        "user",
        "host",
        "machine",
        time_utc="2026-01-02T00:00:00Z",
    )
    for item in (older, newest, middle):
        db.log_run(item)

    assert record_dicts(db.get_runs()) == record_dicts([newest, middle, older])
    assert record_dicts(db.get_runs(application="app")) == record_dicts([newest, older])
    assert record_dicts(db.get_runs(test="one")) == record_dicts([middle, older])
    assert record_dicts(db.get_runs(start=middle.time_utc)) == record_dicts(
        [newest, middle]
    )
    assert record_dicts(db.get_runs(limit=1)) == record_dicts([newest])


def test_get_runs_skips_directory_without_run_record(db: TextFileDatabase) -> None:
    run_directory(
        db, Run("app", "test", "/src", "/run", "/build", "user", "host", "machine")
    ).mkdir(parents=True)
    assert db.get_runs() == []


def test_time_index_uses_utc_hours_and_checks_exact_bounds(
    db: TextFileDatabase, monkeypatch
) -> None:
    boundary = Run(
        "app",
        "smoke",
        "/src",
        "/run",
        "/build",
        "user",
        "host",
        "machine",
        run_id="01800000-0000-7000-8000-000000000001",
        time_utc="2026-01-01T01:00:00Z",
    )
    just_after = Run(
        "app",
        "smoke",
        "/src",
        "/run",
        "/build",
        "user",
        "host",
        "machine",
        run_id="01800000-0000-7000-8000-000000000002",
        time_utc=boundary.time_utc + timedelta(microseconds=1),
    )
    outside_hour = Run(
        "app",
        "smoke",
        "/src",
        "/run",
        "/build",
        "user",
        "host",
        "machine",
        time_utc=boundary.time_utc - timedelta(microseconds=1),
    )
    for item in (outside_hour, just_after, boundary):
        db.log_run(item)

    assert run_directory(db, boundary).parent != run_directory(db, just_after).parent
    index = db.path / "__index_time_utc__" / "2026-01-01T01"
    link = index / str(boundary.run_id)
    assert link.is_symlink()
    assert link.resolve() == run_directory(db, boundary)

    opened = []
    get_run = db.get_run

    def track_read(run_id):
        opened.append(run_id)
        return get_run(run_id)

    monkeypatch.setattr(db, "get_run", track_read)
    query_time = boundary.time_utc.astimezone(timezone(timedelta(hours=-5)))
    assert record_dicts(db.get_runs(start=query_time, end=query_time)) == [
        boundary.as_dict()
    ]
    assert set(opened) == {boundary.run_id, just_after.run_id}


def test_index_link_without_run_record_is_skipped_until_retry(
    db: TextFileDatabase, monkeypatch
) -> None:
    run = Run(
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
    link = db.path / "__index_time_utc__" / "2026-01-01T01" / str(run.run_id)

    def fail_create(*args):
        raise OSError("interrupted before info.json")

    with monkeypatch.context() as patch:
        patch.setattr(db, "_create", fail_create)
        with pytest.raises(OSError, match="interrupted"):
            db.log_run(run)
    assert link.is_symlink()
    assert db.get_runs(start=run.time_utc) == []

    db.log_run(run)
    assert record_dicts(db.get_runs(start=run.time_utc)) == [run.as_dict()]


def test_get_event_and_events_round_trip(db: TextFileDatabase, run: Run) -> None:
    completed = Event(
        run.run_id, EventName.BUILD, EventState.COMPLETED, "2026-01-01T00:00:02Z"
    )
    started = Event(
        run.run_id, EventName.BUILD, EventState.STARTED, "2026-01-01T00:00:01Z"
    )
    submit = Event(
        run.run_id, EventName.SUBMIT, EventState.STARTED, "2026-01-01T00:00:03Z"
    )
    for item in (completed, submit, started):
        db.log_event(item)
    (run_directory(db, run) / "events" / "BUILD" / "notes.json").write_text("ignored")

    assert (
        record_dict(db.get_event(run.run_id, "BUILD", "STARTED")) == started.as_dict()
    )
    assert db.get_event(run.run_id, EventName.BUILD, EventState.FAILED) is None
    assert record_dicts(db.get_events(run.run_id)) == record_dicts(
        [started, completed, submit]
    )


def test_get_metrics_round_trip(db: TextFileDatabase, run: Run) -> None:
    metrics = Metrics(run.run_id, {"count": 3}, "2026-01-01T00:00:00Z")
    db.log_metrics(metrics)
    assert record_dict(db.get_metrics(run.run_id)) == metrics.as_dict()
    assert record_dict(db.get_metrics(str(run.run_id))) == metrics.as_dict()


@pytest.mark.parametrize("payload", ["", "{", "[]", "null"])
def test_corrupt_run_record_raises_clear_error(
    db: TextFileDatabase, run: Run, payload: str
) -> None:
    path = run_directory(db, run) / "info.json"
    path.write_text(payload)
    with pytest.raises(DatabaseCorruptedRecordError) as error:
        db.get_run(run.run_id)
    assert str(path) in str(error.value)


def test_corrupt_event_record_raises_clear_error(
    db: TextFileDatabase, run: Run
) -> None:
    path = run_directory(db, run) / "events" / "BUILD" / "STARTED.json"
    path.parent.mkdir(parents=True)
    path.write_text("{}")
    with pytest.raises(DatabaseCorruptedRecordError) as error:
        db.get_event(run.run_id, EventName.BUILD, EventState.STARTED)
    assert str(path) in str(error.value)


def test_corrupt_metrics_record_raises_clear_error(
    db: TextFileDatabase, run: Run
) -> None:
    path = run_directory(db, run) / "metrics.json"
    path.write_text('{"time_utc":"2026-01-01T00:00:00Z"}')
    with pytest.raises(DatabaseCorruptedRecordError) as error:
        db.get_metrics(run.run_id)
    assert str(path) in str(error.value)


def test_duplicate_after_partial_write_is_not_repaired(
    db: TextFileDatabase, run: Run
) -> None:
    path = run_directory(db, run) / "metrics.json"
    path.write_text("{")
    with pytest.raises(DatabaseDuplicateRecordError):
        db.log_metrics(Metrics(run.run_id, {"a": 2}))
    assert path.read_text() == "{"
    with pytest.raises(DatabaseCorruptedRecordError):
        db.get_metrics(run.run_id)


def test_optional_run_fields_round_trip(db: TextFileDatabase) -> None:
    run = Run(
        "app", "test", "/t", "/r", "/b", "u", "h", "m",
        run_tag="tag", scheduler="slurm", scheduler_account="acct",
    )  # fmt: skip
    db.log_run(run)
    assert db.get_run(run.run_id).as_dict() == run.as_dict()  # type: ignore[union-attr]

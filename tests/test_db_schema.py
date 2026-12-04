import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import pytest

from oth.db import schema
from oth.db.schema import (
    Event,
    EventName,
    EventState,
    Metrics,
    Run,
    to_utc_datetime,
    to_utc_rfc3339_str,
    uuid7,
)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2026-11-06T14:30:00Z", datetime(2026, 11, 6, 14, 30, tzinfo=timezone.utc)),
        (
            "2026-11-06T14:30:00+00:00",
            datetime(2026, 11, 6, 14, 30, tzinfo=timezone.utc),
        ),
        (
            "2026-11-06T14:30:00.5Z",
            datetime(2026, 11, 6, 14, 30, 0, 500000, tzinfo=timezone.utc),
        ),
        (
            "2026-11-06T14:30:00.123456+00:00",
            datetime(2026, 11, 6, 14, 30, 0, 123456, tzinfo=timezone.utc),
        ),
    ],
)
def test_timestamp_accepts_utc(text: str, expected: datetime) -> None:
    assert to_utc_datetime(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "2026-11-06T14:30:00",  # no offset
        "2026-11-06T14:30:00+01:00",  # not UTC
        "2026-11-06T14:30:00-00:00",
        "2026-11-06T14:30:00.1234567Z",  # more than six digits
        "2026-11-06 14:30:00Z",
        "yesterday",
        "",
    ],
)
def test_timestamp_rejects_other_input(text: str) -> None:
    with pytest.raises(ValueError):
        to_utc_datetime(text)


def test_timestamp_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError):
        to_utc_datetime(datetime(2026, 11, 6))  # noqa: DTZ001
    with pytest.raises(ValueError):
        to_utc_rfc3339_str(datetime(2026, 11, 6))  # noqa: DTZ001


def test_timestamp_rejects_wrong_type() -> None:
    with pytest.raises(TypeError):
        to_utc_datetime(12345)  # type: ignore[arg-type]


def test_aware_datetime_is_converted_to_utc() -> None:
    est = timezone(timedelta(hours=-5))
    assert to_utc_datetime(datetime(2026, 11, 6, 9, 30, tzinfo=est)) == datetime(
        2026, 11, 6, 14, 30, tzinfo=timezone.utc
    )


def test_stored_timestamps_are_fixed_width() -> None:
    dt = datetime(2026, 11, 6, 14, 30, tzinfo=timezone.utc)
    assert to_utc_rfc3339_str(dt) == "2026-11-06T14:30:00.000000Z"
    # String order is chronological order
    earlier = to_utc_rfc3339_str(dt)
    later = to_utc_rfc3339_str(dt + timedelta(microseconds=1))
    assert earlier < later


def test_uuid7_shape() -> None:
    u = uuid7()
    assert isinstance(u, UUID)
    assert u.version == 7
    assert u.variant == "specified in RFC 4122"
    assert len(str(u)) == 36


def test_uuid7_embeds_the_current_time() -> None:
    before = int(time.time() * 1000)
    u = uuid7()
    after = int(time.time() * 1000)
    assert before <= u.int >> 80 <= after


def test_uuid7_sorts_by_time(monkeypatch) -> None:
    monkeypatch.setattr(schema.time, "time", lambda: 1.0)
    first = uuid7()
    monkeypatch.setattr(schema.time, "time", lambda: 1.125)
    assert uuid7() > first


def test_uuid7_is_unique() -> None:
    assert len({uuid7() for _ in range(1000)}) == 1000


@pytest.mark.parametrize("seconds", [-1.0, (1 << 48) / 1000 + 1])
def test_uuid7_rejects_out_of_range_time(seconds: float, monkeypatch) -> None:
    monkeypatch.setattr(schema.time, "time", lambda: seconds)
    with pytest.raises(ValueError, match="48 bits"):
        uuid7()


def test_run_defaults() -> None:
    before = datetime.now(timezone.utc)
    r = Run("app", "test", "src", "run", "/build", "user", "host", "machine")
    assert r.run_id.version == 7
    assert before <= r.time_utc <= datetime.now(timezone.utc)
    assert r.path_to_test.is_absolute()
    assert r.path_to_run.is_absolute()


def test_run_as_dict() -> None:
    r = Run(
        "app",
        "test",
        "/src",
        Path("/run"),
        "/build",
        "user",
        "host",
        "machine",
        run_id="550e8400-e29b-41d4-a716-446655440000",
        time_utc="2026-11-06T14:30:00Z",
        run_tag="tag",
        scheduler="slurm",
        scheduler_account="acct",
    )
    assert r.as_dict() == {
        "run_id": "550e8400-e29b-41d4-a716-446655440000",
        "time_utc": "2026-11-06T14:30:00.000000Z",
        "application": "app",
        "test": "test",
        "run_tag": "tag",
        "path_to_test": "/src",
        "path_to_run": "/run",
        "path_to_build": "/build",
        "launch_user": "user",
        "launch_host": "host",
        "machine": "machine",
        "scheduler": "slurm",
        "scheduler_account": "acct",
    }
    assert json.loads(r.as_json()) == r.as_dict()


def test_run_id_is_normalized() -> None:
    r = Run(
        "a",
        "t",
        "/s",
        "/r",
        "/build",
        "user",
        "host",
        "machine",
        run_id="550E8400-E29B-41D4-A716-446655440000",
    )
    assert r.as_dict()["run_id"] == "550e8400-e29b-41d4-a716-446655440000"


def test_run_id_must_be_a_uuid() -> None:
    with pytest.raises(ValueError):
        Run(
            "a",
            "t",
            "/s",
            "/r",
            "/build",
            "user",
            "host",
            "machine",
            run_id="not-a-uuid",
        )
    with pytest.raises(TypeError):
        Run("a", "t", "/s", "/r", "/build", "user", "host", "machine", run_id=42)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"application": "a" * 256},
        {"test": "t" * 256},
        {"path_to_test": "/" + "p" * 2048},
        {"path_to_run": "/" + "p" * 2048},
    ],
)
def test_run_rejects_values_over_the_length_limit(kwargs: dict) -> None:
    args = {
        "application": "a",
        "test": "t",
        "path_to_test": "/s",
        "path_to_run": "/r",
        "path_to_build": "/b",
        "launch_user": "u",
        "launch_host": "h",
        "machine": "m",
    }
    args.update(kwargs)
    with pytest.raises(ValueError, match="maximum"):
        Run(**args)


def test_run_accepts_values_at_the_length_limit() -> None:
    Run("a" * 255, "t" * 255, "/s", "/r", "/build", "user", "host", "machine")


def test_run_length_limit_counts_characters_not_bytes() -> None:
    Run("é" * 255, "t", "/s", "/r", "/build", "user", "host", "machine")


def test_event_as_dict() -> None:
    e = Event(
        "550e8400-e29b-41d4-a716-446655440000",
        EventName.BUILD,
        EventState.STARTED,
        "2026-11-06T14:32:00Z",
    )
    assert e.as_dict() == {
        "run_id": "550e8400-e29b-41d4-a716-446655440000",
        "time_utc": "2026-11-06T14:32:00.000000Z",
        "name": "BUILD",
        "state": "STARTED",
        "details": None,
    }


def test_event_requires_enums() -> None:
    run_id = uuid7()
    with pytest.raises(TypeError):
        Event(run_id, "BUILD", EventState.STARTED)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Event(run_id, EventName.BUILD, "STARTED")  # type: ignore[arg-type]


def test_event_names_and_states_are_the_documented_values() -> None:
    assert [n.value for n in EventName] == ["BUILD", "SUBMIT", "EXECUTE", "CHECK"]
    assert [s.value for s in EventState] == ["STARTED", "COMPLETED", "FAILED"]


def test_metrics_as_dict() -> None:
    m = Metrics(uuid7(), {"a": 1, "b": [1.5, None]}, "2026-11-06T15:00:00Z")
    d = m.as_dict()
    assert d["metrics"] == {"a": 1, "b": [1.5, None]}
    assert d["time_utc"] == "2026-11-06T15:00:00.000000Z"


def test_metrics_must_be_a_dict() -> None:
    with pytest.raises(TypeError):
        Metrics(uuid7(), [1, 2])  # type: ignore[arg-type]


def test_metrics_must_be_serializable() -> None:
    with pytest.raises(TypeError):
        Metrics(uuid7(), {"a": object()})


def test_record_str_and_repr() -> None:
    e = Event(uuid7(), EventName.CHECK, EventState.FAILED)
    assert str(e) == e.as_json()
    assert repr(e) == f"Event({e.as_json()})"


def test_run_optional_fields_default_to_none() -> None:
    r = Run("a", "t", "/s", "/r", "/b", "u", "h", "m", run_tag="", scheduler="")
    assert r.run_tag is None
    assert r.scheduler is None
    assert r.scheduler_account is None

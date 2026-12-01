from typing import Optional

import pytest

from oth.db import Event, EventName, EventState, job_id, run_status

RUN_ID = "01800000-0000-7000-8000-000000000001"


@pytest.mark.parametrize(
    "name,state,label,finished",
    [
        (EventName.BUILD, EventState.STARTED, "BUILDING", False),
        (EventName.BUILD, EventState.COMPLETED, "BUILT", False),
        (EventName.SUBMIT, EventState.STARTED, "SUBMITTING", False),
        (EventName.SUBMIT, EventState.COMPLETED, "SUBMITTED", False),
        (EventName.EXECUTE, EventState.STARTED, "RUNNING", False),
        (EventName.EXECUTE, EventState.COMPLETED, "EXECUTED", False),
        (EventName.CHECK, EventState.STARTED, "CHECKING", False),
        (EventName.CHECK, EventState.COMPLETED, "COMPLETED", True),
        (EventName.BUILD, EventState.FAILED, "FAILED (BUILD)", True),
    ],
)
def test_run_status_follows_latest_event(
    name: EventName, state: EventState, label: str, finished: bool
) -> None:
    earlier = Event(RUN_ID, EventName.BUILD, EventState.STARTED, "2026-01-01T00:00:00Z")
    latest = Event(RUN_ID, name, state, "2026-01-01T00:00:01Z")
    assert run_status([earlier, latest]) == (label, finished)


def test_run_status_without_events() -> None:
    assert run_status([]) == ("CREATED", False)


def test_failed_event_takes_precedence_over_completed_check() -> None:
    failed = Event(RUN_ID, EventName.EXECUTE, EventState.FAILED, "2026-01-01T00:00:00Z")
    checked = Event(
        RUN_ID, EventName.CHECK, EventState.COMPLETED, "2026-01-01T00:00:01Z"
    )
    assert run_status([failed, checked]) == ("FAILED (EXECUTE)", True)


@pytest.mark.parametrize(
    "details,expected",
    [(None, None), ({}, None), ({"job_id": 123}, "123"), ({"job_id": "123"}, "123")],
)
def test_job_id_comes_from_completed_submit(
    details: Optional[dict], expected: Optional[str]
) -> None:
    events = [
        Event(
            RUN_ID, EventName.SUBMIT, EventState.STARTED, details={"job_id": "wrong"}
        ),
        Event(RUN_ID, EventName.SUBMIT, EventState.COMPLETED, details=details),
        Event(
            RUN_ID, EventName.EXECUTE, EventState.COMPLETED, details={"job_id": "wrong"}
        ),
    ]
    assert job_id(events) == expected

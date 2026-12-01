"""Derive run information from its recorded events."""

from typing import Optional, Sequence, Tuple

from .schema import Event, EventName, EventState

_ACTIVITY = {
    (EventName.BUILD, EventState.STARTED): "BUILDING",
    (EventName.BUILD, EventState.COMPLETED): "BUILT",
    (EventName.SUBMIT, EventState.STARTED): "SUBMITTING",
    (EventName.SUBMIT, EventState.COMPLETED): "SUBMITTED",
    (EventName.EXECUTE, EventState.STARTED): "RUNNING",
    (EventName.EXECUTE, EventState.COMPLETED): "EXECUTED",
    (EventName.CHECK, EventState.STARTED): "CHECKING",
}


def run_status(events: Sequence[Event]) -> Tuple[str, bool]:
    """Return the status label and whether the run is finished.

    Events must be in the order they occurred. A failed event takes precedence
    over a completed check. Either marks the run as finished.
    """
    for event in events:
        if event.state is EventState.FAILED:
            return f"FAILED ({event.name.value})", True

    if any(
        e.name is EventName.CHECK and e.state is EventState.COMPLETED for e in events
    ):
        return "COMPLETED", True

    if not events:
        return "CREATED", False
    last: Event = events[-1]
    return _ACTIVITY[(last.name, last.state)], False


def job_id(events: Sequence[Event]) -> Optional[str]:
    """The scheduler job id recorded by the SUBMIT event, if any."""
    for event in events:
        if (
            event.name is EventName.SUBMIT
            and event.state is EventState.COMPLETED
            and event.details
            and "job_id" in event.details
        ):
            return str(event.details["job_id"])
    return None

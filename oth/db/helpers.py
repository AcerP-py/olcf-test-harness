"""Derive run information from its recorded events."""

from typing import Optional, Sequence, Tuple

from .schema import Completion, Event, EventName, EventState, FinalState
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


def final_state_of(event: Event) -> Optional[FinalState]:
    """The final state that this event ends a run in, or None if it does not.

    A failed event ends the run in the failed state of its name, and a completed
    check ends it as successful."""
    if event.state is EventState.FAILED:
        return FinalState(f"{event.name.value}_FAILED")
    if event.name is EventName.CHECK and event.state is EventState.COMPLETED:
        return FinalState.SUCCESSFUL
    return None


def completion_of(
    event: Event, final_state: FinalState, submit: Optional[Event] = None
) -> Completion:
    """The completion that `event` ends a run with, in `final_state`.

    `submit` is the SUBMIT COMPLETED event of the run, if there is one. It
    supplies the job id. The exit code is that of the event itself."""
    exit_code = (event.details or {}).get("exit_code")
    return Completion(
        event.run_id,
        final_state,
        time_utc=event.time_utc,
        job_id=None if submit is None else job_id([submit]),
        exit_code=exit_code if isinstance(exit_code, int) else None,
    )


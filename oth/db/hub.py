import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional, TypeVar, Union
from uuid import UUID

from oth.libraries.output_hub import oh

from .helpers import completion_of, final_state_of
from .local import LocalDatabase
from .schema import (
    Completion,
    DatabaseBackend,
    DatabaseDuplicateRecordError,
    DatabaseError,
    Event,
    EventName,
    EventState,
    Metrics,
    Run,
)

T = TypeVar("T")

# Failures of the storage itself: the backend's own errors, SQLite, and file I/O
_DATABASE_ERRORS = (DatabaseError, sqlite3.Error, OSError)


class DBHub:
    """Writes records to every enabled backend and reads events back.

    A backend that cannot be set up is fatal: the process exits. A database error
    on a write is logged and does not affect the other backends. Any other
    exception on a write is a logic error and propagates. A read that fails finds
    nothing. Only readable backends are read."""

    def __init__(self):
        self.db_backends: List[DatabaseBackend] = []

        # Reads use the first backend that has the record
        self._add_backend(LocalDatabase)

    def _add_backend(self, backend_type: Callable[[], DatabaseBackend]) -> None:
        try:
            self.db_backends.append(backend_type())
        except Exception as e:
            oh.log_error(
                f"{backend_type.__name__}: cannot be set up: {e}", exc_info=True
            )
            sys.exit(1)

    def _log_all(self, stream: str, write: Callable[[DatabaseBackend], None]) -> None:
        """Write to every backend. One backend failing never skips the others.

        Only database errors are skipped. Anything else is a logic error and
        propagates."""
        for backend in self.db_backends:
            name: str = type(backend).__name__
            try:
                write(backend)
            except DatabaseDuplicateRecordError as e:
                oh.log_error(f"{name}: duplicate record in {stream!r}: {e}")
            except _DATABASE_ERRORS as e:
                oh.log_error(
                    f"{name}: failed to write to {stream!r}: {e}", exc_info=True
                )

    def log_run(self, run: Run) -> None:
        self._log_all("runs", lambda b: b.log_run(run))

    def log_event(
        self, event: Event, path_to_run: Optional[Union[Path, str]] = None
    ) -> None:
        """Log the event. The event that ends a run also logs its completion.

        `path_to_run` is the run archive of the run. Give it when it is known, so
        that no backend has to look the run up. Only an event that ends the run reads
        anything: the SUBMIT event, for the job id of the completion."""
        self._log_all("events", lambda b: b.log_event(event, path_to_run))

        # Only an event that ends the run needs anything else. The job id is in
        # the SUBMIT event, which is the one thing read, from the run archive.
        final_state = final_state_of(event)
        if final_state is None:
            return

        try:
            submit = self.get_event(
                event.run_id, EventName.SUBMIT, EventState.COMPLETED, path_to_run
            )
            completion = completion_of(event, final_state, submit)
        except (TypeError, ValueError) as e:
            oh.log_error(f"The completion of run {event.run_id} is not logged: {e}")
            return
        self.log_completion(completion)

    def log_metrics(self, metrics: Metrics) -> None:
        self._log_all("metrics", lambda b: b.log_metrics(metrics))

    def log_completion(self, completion: Completion) -> None:
        self._log_all("completions", lambda b: b.log_completion(completion))

    def _get_first(self, what: str, read: Callable[[DatabaseBackend], Optional[T]]):
        """The first result from a readable backend that has one, or None."""
        for backend in self.db_backends:
            if not backend.IS_READABLE:
                continue
            try:
                result = read(backend)
            except Exception as e:
                oh.log_error(
                    f"{type(backend).__name__}: failed to read {what}: {e}",
                    exc_info=True,
                )
                continue
            if result:
                return result
        return None

    def get_run(self, run_id: Union[UUID, str]) -> Optional[Run]:
        """The run from the first readable backend that has it, or None."""
        return self._get_first(f"run {run_id}", lambda b: b.get_run(run_id))

    def get_runs(
        self,
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
        limit: Optional[int] = None,
        application: Optional[str] = None,
        test: Optional[str] = None,
    ) -> List[Run]:
        """The runs from the first readable backend that has any, newest first."""
        return (
            self._get_first(
                "runs",
                lambda b: b.get_runs(
                    start=start,
                    end=end,
                    limit=limit,
                    application=application,
                    test=test,
                ),
            )
            or []
        )

    def get_event(
        self,
        run_id: Union[UUID, str],
        name: Union[EventName, str],
        state: Union[EventState, str],
        path_to_run: Optional[Union[Path, str]] = None,
    ) -> Optional[Event]:
        """The event from the first readable backend that has it, or None."""
        return self._get_first(
            f"event {name} {state} of run {run_id}",
            lambda b: b.get_event(run_id, name, state, path_to_run),
        )

    def get_events(self, run_id: Union[UUID, str]) -> List[Event]:
        """The events of the run from the first readable backend that has any."""
        return (
            self._get_first(f"events of run {run_id}", lambda b: b.get_events(run_id))
            or []
        )

    def get_metrics(self, run_id: Union[UUID, str]) -> Optional[Metrics]:
        """The metrics from the first readable backend that has them, or None."""
        return self._get_first(
            f"metrics of run {run_id}", lambda b: b.get_metrics(run_id)
        )

    def get_completion(self, run_id: Union[UUID, str]) -> Optional[Completion]:
        """The completion from the first readable backend that has it, or None."""
        return self._get_first(
            f"completion of run {run_id}", lambda b: b.get_completion(run_id)
        )

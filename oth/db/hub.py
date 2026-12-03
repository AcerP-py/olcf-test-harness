import sqlite3
import sys
from datetime import datetime
from typing import Callable, List, Optional, TypeVar, Union
from uuid import UUID

from oth.config import get_config
from oth.libraries.output_hub import oh

from .schema import (
    DatabaseBackend,
    DatabaseDuplicateRecordError,
    DatabaseError,
    Event,
    EventName,
    EventState,
    Metrics,
    Run,
)
from .sqlite import SQLiteDatabase
from .text_file import TextFileDatabase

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

        cfg = get_config()
        # Reads use the first backend that has the record, so SQLite goes first
        if cfg.db_sqlite_enable == "1":
            self._add_backend(SQLiteDatabase)
        if cfg.db_tf_enable == "1":
            self._add_backend(TextFileDatabase)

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

    def log_event(self, event: Event) -> None:
        self._log_all("events", lambda b: b.log_event(event))

    def log_metrics(self, metrics: Metrics) -> None:
        self._log_all("metrics", lambda b: b.log_metrics(metrics))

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
    ) -> Optional[Event]:
        """The event from the first readable backend that has it, or None."""
        return self._get_first(
            f"event {name} {state} of run {run_id}",
            lambda b: b.get_event(run_id, name, state),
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

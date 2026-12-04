import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Generator, List, Optional, Tuple, Union
from uuid import UUID

from oth.config import get_config
from oth.libraries.output_hub import oh

from .schema import (
    DatabaseBackend,
    DatabaseDuplicateRecordError,
    DatabaseRunNotFoundError,
    Event,
    EventName,
    EventState,
    Metrics,
    Run,
    _to_event_name,
    _to_event_state,
    _to_uuid,
    sort_events,
)

_EPOCH: datetime = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MICROSECOND: timedelta = timedelta(microseconds=1)


def _to_micros(value: datetime) -> int:
    """Microseconds since the Unix epoch. Integer arithmetic, because going
    through a float timestamp can lose a microsecond."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("naive datetime has no timezone information")
    return (value.astimezone(timezone.utc) - _EPOCH) // _MICROSECOND


def _from_micros(value: int) -> datetime:
    return _EPOCH + timedelta(microseconds=value)


def _blob(run_id: Union[UUID, str]) -> bytes:
    return _to_uuid(run_id).bytes


class SQLiteDatabase(DatabaseBackend):
    """Backend that retains every record.

    `runs`, `events` and `metrics` are all write-once: a second write with the same
    natural key, which is (run_id, name, state) for an event, is a duplicate.

    A connection is opened for each call, so processes sharing the file never
    share a connection. The database file must be on a filesystem that supports
    SQLite locking.
    """

    IS_READABLE: bool = True

    SQLITE_SCHEMA_VERSION: int = 1

    # Seconds to wait for another process's write lock
    _BUSY_TIMEOUT: float = 30.0

    _SCHEMA: str = """
CREATE TABLE IF NOT EXISTS runs (
    run_id              BLOB PRIMARY KEY CHECK (length(run_id) = 16),
    occurred_at         INTEGER NOT NULL,
    application         TEXT NOT NULL,
    test                TEXT NOT NULL,
    path_to_application TEXT NOT NULL,
    path_to_run         TEXT NOT NULL,
    scheduler           TEXT
);

CREATE TABLE IF NOT EXISTS events (
    run_id      BLOB NOT NULL,
    name        TEXT NOT NULL CHECK (
        name IN ('BUILD', 'SUBMIT', 'EXECUTE', 'CHECK')
    ),
    state       TEXT NOT NULL CHECK (
        state IN ('STARTED', 'COMPLETED', 'FAILED')
    ),
    occurred_at INTEGER NOT NULL,
    details     TEXT CHECK (
        details IS NULL OR json_valid(details)
    ),

    PRIMARY KEY (run_id, name, state),

    FOREIGN KEY (run_id)
        REFERENCES runs(run_id)
        ON DELETE CASCADE
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS metrics (
    run_id      BLOB PRIMARY KEY,
    occurred_at INTEGER NOT NULL,
    metrics     TEXT NOT NULL CHECK (
        json_valid(metrics)
    ),

    FOREIGN KEY (run_id)
        REFERENCES runs(run_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_runs_occurred_at
    ON runs(occurred_at DESC, run_id DESC);

CREATE INDEX IF NOT EXISTS idx_runs_application_test_occurred_at
    ON runs(application, test, occurred_at DESC, run_id DESC);

-- Readable forms for use from the sqlite3 shell. The tables store run_id as 16
-- bytes and times as integer microseconds since the Unix epoch, UTC.
CREATE VIEW IF NOT EXISTS v_runs AS
SELECT
    {uuid} AS run_id,
    {time} AS occurred_at,
    application, test, path_to_application, path_to_run, scheduler
FROM runs;

CREATE VIEW IF NOT EXISTS v_events AS
SELECT
    {uuid} AS run_id,
    name, state,
    {time} AS occurred_at,
    details
FROM events;

CREATE VIEW IF NOT EXISTS v_metrics AS
SELECT
    {uuid} AS run_id,
    {time} AS occurred_at,
    metrics
FROM metrics;
""".format(
        uuid=(
            "lower(substr(hex(run_id), 1, 8) || '-' || substr(hex(run_id), 9, 4)"
            " || '-' || substr(hex(run_id), 13, 4) || '-' || substr(hex(run_id), 17, 4)"
            " || '-' || substr(hex(run_id), 21))"
        ),
        time=(
            "strftime('%Y-%m-%dT%H:%M:%S', occurred_at / 1000000, 'unixepoch')"
            " || printf('.%06dZ', occurred_at % 1000000)"
        ),
    )

    # ------------------------------------------------------------------ setup

    def __init__(self):
        # The config requires this setting whenever the backend is enabled
        self.path: Path = Path(get_config().db_sqlite_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

        self._initialize()
        oh.log_debug(
            f"SQLite database ready at {self.path} (version {self.SQLITE_SCHEMA_VERSION})"
        )

    def _initialize(self) -> None:
        with self._transaction() as conn:
            version: int = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                # commit the open transaction
                for statement in self._SCHEMA.split(";"):
                    if statement.strip():
                        conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {self.SQLITE_SCHEMA_VERSION}")
            elif version != self.SQLITE_SCHEMA_VERSION:
                raise ValueError(
                    f"supported SQLite schema version is "
                    f"{self.SQLITE_SCHEMA_VERSION!r}, "
                    f"'{self.path}' is version {version!r}"
                )
        if version == 0:
            oh.log_info(
                f"Initialized SQLite database at {self.path} "
                f"(version {self.SQLITE_SCHEMA_VERSION})"
            )

    # ------------------------------------------------------------ connections

    @contextmanager
    def _transaction(self) -> Generator[sqlite3.Connection, None, None]:
        """A connection inside a write transaction, committed on success."""
        # isolation_level=None: transactions are controlled explicitly here
        with closing(
            sqlite3.connect(
                str(self.path), timeout=self._BUSY_TIMEOUT, isolation_level=None
            )
        ) as conn:
            # Off by default in SQLite and set per connection
            conn.execute("PRAGMA foreign_keys = ON")
            # IMMEDIATE takes the write lock now, so check-then-write is atomic
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def _fetch(self, query: str, params: tuple) -> list:
        with closing(
            sqlite3.connect(str(self.path), timeout=self._BUSY_TIMEOUT)
        ) as conn:
            return conn.execute(query, params).fetchall()

    @staticmethod
    def _load_details(text: Optional[str]) -> Optional[dict]:
        return None if text is None else json.loads(text)

    @staticmethod
    def _require_run(conn: sqlite3.Connection, run_id: Union[UUID, str]) -> None:
        if (
            conn.execute(
                "SELECT 1 FROM runs WHERE run_id = ?", (_blob(run_id),)
            ).fetchone()
            is None
        ):
            raise DatabaseRunNotFoundError(str(_to_uuid(run_id)))

    @staticmethod
    def _insert(
        conn: sqlite3.Connection,
        statement: str,
        values: Tuple,
        record: str,
        stream: str,
    ) -> None:
        try:
            conn.execute(statement, values)
        except sqlite3.IntegrityError:
            raise DatabaseDuplicateRecordError(record, stream) from None

    # ----------------------------------------------------------------- writes

    def log_run(self, run: Run) -> None:
        record: dict = run.as_dict()

        with self._transaction() as conn:
            self._insert(
                conn,
                "INSERT INTO runs (run_id, occurred_at, application, test, "
                "path_to_application, path_to_run, scheduler) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    _blob(run.run_id),
                    _to_micros(run.occurred_at),
                    record["application"],
                    record["test"],
                    record["path_to_application"],
                    record["path_to_run"],
                    record["scheduler"],
                ),
                run.as_json(),
                "runs",
            )
        oh.log_debug(f"SQLite database at {self.path} stored run {run.run_id}")

    def log_event(self, event: Event) -> None:
        record: dict = event.as_dict()

        with self._transaction() as conn:
            self._require_run(conn, event.run_id)
            self._insert(
                conn,
                "INSERT INTO events (run_id, name, state, occurred_at, details) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    _blob(event.run_id),
                    record["name"],
                    record["state"],
                    _to_micros(event.occurred_at),
                    None
                    if record["details"] is None
                    else json.dumps(record["details"]),
                ),
                event.as_json(),
                "events",
            )
        oh.log_debug(
            f"SQLite database at {self.path} stored {event.name.value} "
            f"{event.state.value} for run {event.run_id}"
        )

    def log_metrics(self, metrics: Metrics) -> None:
        record: dict = metrics.as_dict()

        with self._transaction() as conn:
            self._require_run(conn, metrics.run_id)
            self._insert(
                conn,
                "INSERT INTO metrics (run_id, occurred_at, metrics) VALUES (?, ?, ?)",
                (
                    _blob(metrics.run_id),
                    _to_micros(metrics.occurred_at),
                    json.dumps(record["metrics"]),
                ),
                metrics.as_json(),
                "metrics",
            )
        oh.log_debug(
            f"SQLite database at {self.path} stored metrics for run {metrics.run_id}"
        )

    # ------------------------------------------------------------------ reads

    def get_run(self, run_id: Union[UUID, str]) -> Optional[Run]:
        rows: list = self._fetch(
            "SELECT occurred_at, application, test, path_to_application, "
            "path_to_run, scheduler FROM runs WHERE run_id = ?",
            (_blob(run_id),),
        )
        if not rows:
            return None
        occurred_at, application, test, path_app, path_run, scheduler = rows[0]
        return Run(
            application,
            test,
            path_app,
            path_run,
            run_id=run_id,
            occurred_at=_from_micros(occurred_at),
            scheduler=scheduler,
        )

    def get_runs(
        self,
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
        limit: Optional[int] = None,
        application: Optional[str] = None,
        test: Optional[str] = None,
    ) -> List[Run]:
        conditions: List[str] = []
        params: list = []
        if start is not None:
            conditions.append("occurred_at >= ?")
            params.append(_to_micros(start))
        if end is not None:
            conditions.append("occurred_at <= ?")
            params.append(_to_micros(end))
        if application is not None:
            conditions.append("application = ?")
            params.append(application)
        if test is not None:
            conditions.append("test = ?")
            params.append(test)

        query: str = (
            "SELECT run_id, occurred_at, application, test, path_to_application, "
            "path_to_run, scheduler FROM runs"
        )
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY occurred_at DESC, run_id DESC"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)

        runs = [
            Run(
                application=application_,
                test=test_,
                path_to_application=path_app,
                path_to_run=path_run,
                run_id=UUID(bytes=run_id),
                occurred_at=_from_micros(occurred_at),
                scheduler=scheduler,
            )
            for (
                run_id,
                occurred_at,
                application_,
                test_,
                path_app,
                path_run,
                scheduler,
            ) in self._fetch(query, tuple(params))
        ]
        oh.log_debug(
            f"SQLite database at {self.path} returned {len(runs)} runs "
            f"(start={start}, end={end}, application={application!r}, "
            f"test={test!r}, limit={limit})"
        )
        return runs

    def get_event(
        self,
        run_id: Union[UUID, str],
        name: Union[EventName, str],
        state: Union[EventState, str],
    ) -> Optional[Event]:
        name, state = _to_event_name(name), _to_event_state(state)
        rows: list = self._fetch(
            "SELECT occurred_at, details FROM events "
            "WHERE run_id = ? AND name = ? AND state = ?",
            (_blob(run_id), name.value, state.value),
        )
        if not rows:
            return None
        return Event(
            run_id,
            name,
            state,
            occurred_at=_from_micros(rows[0][0]),
            details=self._load_details(rows[0][1]),
        )

    def get_events(self, run_id: Union[UUID, str]) -> List[Event]:
        rows: list = self._fetch(
            "SELECT name, state, occurred_at, details FROM events WHERE run_id = ?",
            (_blob(run_id),),
        )
        events = sort_events(
            Event(
                run_id,
                EventName(name),
                EventState(state),
                occurred_at=_from_micros(occurred_at),
                details=self._load_details(details),
            )
            for name, state, occurred_at, details in rows
        )
        oh.log_debug(
            f"SQLite database at {self.path} found {len(events)} events for run {run_id}"
        )
        return events

    def get_metrics(self, run_id: Union[UUID, str]) -> Optional[Metrics]:
        rows: list = self._fetch(
            "SELECT occurred_at, metrics FROM metrics WHERE run_id = ?",
            (_blob(run_id),),
        )
        if not rows:
            return None
        return Metrics(
            run_id, json.loads(rows[0][1]), occurred_at=_from_micros(rows[0][0])
        )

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
    Completion,
    DatabaseBackend,
    DatabaseDuplicateRecordError,
    DatabaseRunNotFoundError,
    Event,
    EventName,
    EventState,
    FinalState,
    Metrics,
    Run,
    _to_event_name,
    _to_event_state,
    _to_final_state,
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

    # The columns of the runs table after run_id and time_utc, in the order of Run
    _RUN_FIELDS: Tuple[str, ...] = (
        "application",
        "test",
        "run_tag",
        "path_to_test",
        "path_to_run",
        "path_to_build",
        "launch_user",
        "launch_host",
        "machine",
        "scheduler",
        "scheduler_account",
    )

    _SCHEMA: str = """
CREATE TABLE IF NOT EXISTS runs (
    run_id              BLOB PRIMARY KEY CHECK (length(run_id) = 16),
    time_utc            INTEGER NOT NULL,
    application         TEXT NOT NULL,
    test                TEXT NOT NULL,
    run_tag             TEXT,
    path_to_test        TEXT NOT NULL,
    path_to_run         TEXT NOT NULL,
    path_to_build       TEXT NOT NULL,
    launch_user         TEXT NOT NULL,
    launch_host         TEXT NOT NULL,
    machine             TEXT NOT NULL,
    scheduler           TEXT,
    scheduler_account   TEXT
);

CREATE TABLE IF NOT EXISTS events (
    run_id      BLOB NOT NULL,
    name        TEXT NOT NULL CHECK (
        name IN ('BUILD', 'SUBMIT', 'EXECUTE', 'CHECK')
    ),
    state       TEXT NOT NULL CHECK (
        state IN ('STARTED', 'COMPLETED', 'FAILED')
    ),
    time_utc INTEGER NOT NULL,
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
    time_utc INTEGER NOT NULL,
    metrics     TEXT NOT NULL CHECK (
        json_valid(metrics)
    ),

    FOREIGN KEY (run_id)
        REFERENCES runs(run_id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS completions (
    run_id      BLOB PRIMARY KEY CHECK (length(run_id) = 16),
    time_utc    INTEGER NOT NULL,
    final_state TEXT NOT NULL CHECK (
        final_state IN ({final_states})
    ),
    job_id      TEXT,
    exit_code   INTEGER,

    FOREIGN KEY (run_id)
        REFERENCES runs(run_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_runs_time_utc
    ON runs(time_utc DESC, run_id DESC);

CREATE INDEX IF NOT EXISTS idx_runs_application_test_time_utc
    ON runs(application, test, time_utc DESC, run_id DESC);

-- Readable forms for use from the sqlite3 shell. The tables store run_id as 16
-- bytes and times as integer microseconds since the Unix epoch, UTC.
CREATE VIEW IF NOT EXISTS v_runs AS
SELECT
    {uuid} AS run_id,
    {time} AS time_utc,
    application, test, run_tag, path_to_test, path_to_run, path_to_build,
    launch_user, launch_host, machine, scheduler, scheduler_account
FROM runs;

CREATE VIEW IF NOT EXISTS v_events AS
SELECT
    {uuid} AS run_id,
    name, state,
    {time} AS time_utc,
    details
FROM events;

CREATE VIEW IF NOT EXISTS v_metrics AS
SELECT
    {uuid} AS run_id,
    {time} AS time_utc,
    metrics
FROM metrics;

CREATE VIEW IF NOT EXISTS v_completions AS
SELECT
    {uuid} AS run_id,
    {time} AS time_utc,
    final_state, job_id, exit_code
FROM completions;
""".format(
        final_states=", ".join(f"'{state.value}'" for state in FinalState),
        uuid=(
            "lower(substr(hex(run_id), 1, 8) || '-' || substr(hex(run_id), 9, 4)"
            " || '-' || substr(hex(run_id), 13, 4) || '-' || substr(hex(run_id), 17, 4)"
            " || '-' || substr(hex(run_id), 21))"
        ),
        time=(
            "strftime('%Y-%m-%dT%H:%M:%S', time_utc / 1000000, 'unixepoch')"
            " || printf('.%06dZ', time_utc % 1000000)"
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

    @classmethod
    def _insert(
        cls,
        conn: sqlite3.Connection,
        statement: str,
        values: Tuple,
        record: str,
        stream: str,
        run_id: Optional[Union[UUID, str]] = None,
    ) -> None:
        """Insert a record. An integrity error is a duplicate record or, when `run_id`
        is given, possibly a run that is not there, since the foreign key fails with
        the same error. Only then is the run looked up, to tell which one it was."""
        try:
            conn.execute(statement, values)
        except sqlite3.IntegrityError:
            if run_id is not None:
                cls._require_run(conn, run_id)
            raise DatabaseDuplicateRecordError(record, stream) from None

    # ----------------------------------------------------------------- writes

    def log_run(self, run: Run) -> None:
        record: dict = run.as_dict()

        with self._transaction() as conn:
            self._insert(
                conn,
                f"INSERT INTO runs (run_id, time_utc, {', '.join(self._RUN_FIELDS)}) "
                f"VALUES (?, ?{', ?' * len(self._RUN_FIELDS)})",
                (
                    _blob(run.run_id),
                    _to_micros(run.time_utc),
                    *(record[field] for field in self._RUN_FIELDS),
                ),
                run.as_json(),
                "runs",
            )
        oh.log_debug(f"SQLite database at {self.path} stored run {run.run_id}")

    def log_event(self, event: Event) -> None:
        record: dict = event.as_dict()

        with self._transaction() as conn:
            self._insert(
                conn,
                "INSERT INTO events (run_id, name, state, time_utc, details) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    _blob(event.run_id),
                    record["name"],
                    record["state"],
                    _to_micros(event.time_utc),
                    None
                    if record["details"] is None
                    else json.dumps(record["details"]),
                ),
                event.as_json(),
                "events",
                event.run_id,
            )
        oh.log_debug(
            f"SQLite database at {self.path} stored {event.name.value} "
            f"{event.state.value} for run {event.run_id}"
        )

    def log_metrics(self, metrics: Metrics) -> None:
        record: dict = metrics.as_dict()

        with self._transaction() as conn:
            self._insert(
                conn,
                "INSERT INTO metrics (run_id, time_utc, metrics) VALUES (?, ?, ?)",
                (
                    _blob(metrics.run_id),
                    _to_micros(metrics.time_utc),
                    json.dumps(record["metrics"]),
                ),
                metrics.as_json(),
                "metrics",
                metrics.run_id,
            )
        oh.log_debug(
            f"SQLite database at {self.path} stored metrics for run {metrics.run_id}"
        )

    def log_completion(self, completion: Completion) -> None:
        record: dict = completion.as_dict()

        with self._transaction() as conn:
            self._insert(
                conn,
                "INSERT INTO completions "
                "(run_id, time_utc, final_state, job_id, exit_code) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    _blob(completion.run_id),
                    _to_micros(completion.time_utc),
                    record["final_state"],
                    record["job_id"],
                    record["exit_code"],
                ),
                completion.as_json(),
                "completions",
                completion.run_id,
            )
        oh.log_debug(
            f"SQLite database at {self.path} stored completion "
            f"{completion.final_state.value} for run {completion.run_id}"
        )

    # ------------------------------------------------------------------ reads

    def get_run(self, run_id: Union[UUID, str]) -> Optional[Run]:
        rows: list = self._fetch(
            f"SELECT run_id, time_utc, {', '.join(self._RUN_FIELDS)} "
            "FROM runs WHERE run_id = ?",
            (_blob(run_id),),
        )
        return self._to_run(rows[0]) if rows else None

    @staticmethod
    def _to_run(row: tuple) -> Run:
        """A run from a row of run_id, time_utc, and then the ``_RUN_FIELDS``."""
        run_id, time_utc, *fields = row
        return Run(
            **dict(zip(SQLiteDatabase._RUN_FIELDS, fields)),
            run_id=UUID(bytes=run_id),
            time_utc=_from_micros(time_utc),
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
            conditions.append("time_utc >= ?")
            params.append(_to_micros(start))
        if end is not None:
            conditions.append("time_utc <= ?")
            params.append(_to_micros(end))
        if application is not None:
            conditions.append("application = ?")
            params.append(application)
        if test is not None:
            conditions.append("test = ?")
            params.append(test)

        query: str = f"SELECT run_id, time_utc, {', '.join(self._RUN_FIELDS)} FROM runs"
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY time_utc DESC, run_id DESC"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)

        runs = [self._to_run(row) for row in self._fetch(query, tuple(params))]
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
            "SELECT time_utc, details FROM events "
            "WHERE run_id = ? AND name = ? AND state = ?",
            (_blob(run_id), name.value, state.value),
        )
        if not rows:
            return None
        return Event(
            run_id,
            name,
            state,
            time_utc=_from_micros(rows[0][0]),
            details=self._load_details(rows[0][1]),
        )

    def get_events(self, run_id: Union[UUID, str]) -> List[Event]:
        rows: list = self._fetch(
            "SELECT name, state, time_utc, details FROM events WHERE run_id = ?",
            (_blob(run_id),),
        )
        events = sort_events(
            Event(
                run_id,
                EventName(name),
                EventState(state),
                time_utc=_from_micros(time_utc),
                details=self._load_details(details),
            )
            for name, state, time_utc, details in rows
        )
        oh.log_debug(
            f"SQLite database at {self.path} found {len(events)} events for run {run_id}"
        )
        return events

    def get_metrics(self, run_id: Union[UUID, str]) -> Optional[Metrics]:
        rows: list = self._fetch(
            "SELECT time_utc, metrics FROM metrics WHERE run_id = ?",
            (_blob(run_id),),
        )
        if not rows:
            return None
        return Metrics(
            run_id, json.loads(rows[0][1]), time_utc=_from_micros(rows[0][0])
        )

    def get_completion(self, run_id: Union[UUID, str]) -> Optional[Completion]:
        rows: list = self._fetch(
            "SELECT time_utc, final_state, job_id, exit_code "
            "FROM completions WHERE run_id = ?",
            (_blob(run_id),),
        )
        if not rows:
            return None
        time_utc, final_state, job_id, exit_code = rows[0]
        return Completion(
            run_id,
            _to_final_state(final_state),
            time_utc=_from_micros(time_utc),
            job_id=job_id,
            exit_code=exit_code,
        )

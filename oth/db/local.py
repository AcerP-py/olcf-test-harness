import json
import os
import socket
import sqlite3
from contextlib import closing, contextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, Generator, List, Optional, Tuple, TypeVar, Union
from uuid import UUID

from oth.config import get_config
from oth.libraries.output_hub import oh

from .schema import (
    Completion,
    DatabaseBackend,
    DatabaseCorruptedRecordError,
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

T = TypeVar("T")

METRICS_FILENAME = "metrics.txt"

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


def _to_number(value: str) -> Union[int, float, str]:
    for convert in (int, float):
        try:
            return convert(value)
        except ValueError:
            pass
    return value


def parse_metrics(path: Union[Path, str]) -> Dict[str, Union[int, float, str]]:
    """Read ``metric = value`` lines. Numbers are stored as numbers.

    Lines starting with # are comments. Spaces in a name become underscores.
    Returns an empty dict when the file does not exist.
    """
    metrics: Dict[str, Union[int, float, str]] = {}
    if not Path(path).is_file():
        oh.log_info(f"File {METRICS_FILENAME} not found")
        return metrics

    with Path(path).open() as metrics_file:
        for line in metrics_file:
            if line.startswith("#") or not line.strip():
                continue
            parts = line.split("=")
            if len(parts) != 2:
                oh.log_error(
                    f"Found a line in {METRICS_FILENAME} with 0 or >1 equals "
                    f"signs:\n{line.strip()}"
                )
                continue
            name = parts[0].strip().replace(" ", "_")
            value = parts[1].strip()
            if not name:
                oh.log_warning(f"Skipping line with no metric name: {line.strip()}")
                continue
            if not value:
                oh.log_warning(f"Skipping metric with no value: {name}")
                continue
            metrics[name] = _to_number(value)
    return metrics


class LocalDatabase(DatabaseBackend):
    """The database that lives on the local file system.

    Two stores make it up:

    * SQLite holds the ``runs`` and ``completions`` streams, which are written
      once per run. Both are write-once: a second write with the same run_id is
      a duplicate.
    * The run archive of each run holds the rest, as files::

          <path_to_run>/events/<NAME>_<STATE>.json   one event
          <path_to_run>/metrics.txt                  the metrics, ``name = value``

    Events are created with exclusive-create semantics, whole or not at all, and
    are never overwritten. The user creates ``metrics.txt``, so writing metrics
    is a no-op, and reading them parses the file.

    Events and metrics are found through the path to the run archive. Pass it
    when it is known. Without it the run is looked up in SQLite, which takes a
    lock on the database file.

    SQLite opens a connection for each call, so processes sharing the file never
    share a connection. The database file must be on a filesystem that supports
    SQLite locking. It is set up on first use, not when the object is created.
    """

    IS_READABLE: bool = True

    LOCAL_SCHEMA_VERSION: int = 1

    # Seconds to wait for another process's write lock
    _BUSY_TIMEOUT: float = 30.0

    _EVENTS_DIR: str = "events"
    _ENCODING: str = "utf-8"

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
        self.path: Path = Path(get_config().db_local_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

        # The database file is not touched until a run or a completion is
        # read or written, so a job that only writes events never locks it
        self._is_ready: bool = False
        oh.log_debug(f"Local database at {self.path}")

    def _ensure_ready(self) -> None:
        if self._is_ready:
            return

        with self._open_transaction() as conn:
            version: int = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                for statement in self._SCHEMA.split(";"):
                    if statement.strip():
                        conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {self.LOCAL_SCHEMA_VERSION}")
            elif version != self.LOCAL_SCHEMA_VERSION:
                raise ValueError(
                    f"supported local database version is "
                    f"{self.LOCAL_SCHEMA_VERSION!r}, "
                    f"'{self.path}' is version {version!r}"
                )
        self._is_ready = True
        if version == 0:
            oh.log_debug(
                f"Initialized local database at {self.path} "
                f"(version {self.LOCAL_SCHEMA_VERSION})"
            )

    # ------------------------------------------------------------ connections

    @contextmanager
    def _open_transaction(self) -> Generator[sqlite3.Connection, None, None]:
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

    @contextmanager
    def _transaction(self) -> Generator[sqlite3.Connection, None, None]:
        self._ensure_ready()
        with self._open_transaction() as conn:
            yield conn

    def _fetch(self, query: str, params: tuple) -> list:
        self._ensure_ready()
        with closing(
            sqlite3.connect(str(self.path), timeout=self._BUSY_TIMEOUT)
        ) as conn:
            return conn.execute(query, params).fetchall()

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

    # ------------------------------------------------------------------ files

    def _run_archive(
        self, run_id: Union[UUID, str], path_to_run: Optional[Union[Path, str]] = None
    ) -> Optional[Path]:
        """The run archive: the given path, else the one in the run record."""
        if path_to_run is not None:
            return Path(path_to_run)
        run: Optional[Run] = self.get_run(run_id)
        return None if run is None else run.path_to_run

    @classmethod
    def _write_new(cls, path: Path, content: str) -> None:
        """Create `path` with `content`, whole or not at all.

        The content is written under another name and renamed to `path`, so a
        reader never sees half a file. Raises FileExistsError if `path` exists.
        A rename replaces what is there, so the check is made first. Two
        processes writing the same event at once could both pass it, but a run
        never repeats an event."""
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            raise FileExistsError(str(path))

        temporary: Path = path.with_name(
            f".{path.name}.{socket.gethostname()}.{os.getpid()}.tmp"
        )
        try:
            with temporary.open("w", encoding=cls._ENCODING) as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            temporary.replace(path)
        except BaseException:
            with suppress(FileNotFoundError):
                temporary.unlink()
            raise

    @classmethod
    def _load(cls, path: Path, build: Callable[[dict], T]) -> Optional[T]:
        """Build an object from the JSON record in `path`, None if there is no file.

        A record that does not describe a valid object is corrupt."""
        try:
            text: str = path.read_text(encoding=cls._ENCODING)
        except FileNotFoundError:
            return None
        try:
            record = json.loads(text)
            if not isinstance(record, dict):
                raise ValueError("not a JSON object")
            return build(record)
        except (ValueError, KeyError, TypeError) as e:
            raise DatabaseCorruptedRecordError(
                str(path), f"{type(e).__name__}: {e}"
            ) from e

    def _event_path(
        self, path_to_run: Path, name: EventName, state: EventState
    ) -> Path:
        return path_to_run / self._EVENTS_DIR / f"{name.value}_{state.value}.json"

    @classmethod
    def _load_event(cls, path: Path, run_id: Union[UUID, str]) -> Optional[Event]:
        """The event in `path`, None if there is no file. An event of another
        run than `run_id`, such as a file in the wrong run archive, is corrupt."""
        expected: UUID = _to_uuid(run_id)

        def build(record: dict) -> Event:
            event = Event(
                record["run_id"],
                EventName(record["name"]),
                EventState(record["state"]),
                time_utc=record["time_utc"],
                details=record.get("details"),
            )
            if event.run_id != expected:
                raise ValueError(f"the event is of run {event.run_id}, not {expected}")
            return event

        return cls._load(path, build)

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
        oh.log_debug(f"Local database at {self.path} stored run {run.run_id}")

    def log_event(
        self, event: Event, path_to_run: Optional[Union[Path, str]] = None
    ) -> None:
        archive: Optional[Path] = self._run_archive(event.run_id, path_to_run)
        if archive is None:
            raise DatabaseRunNotFoundError(str(event.run_id))

        path: Path = self._event_path(archive, event.name, event.state)
        try:
            self._write_new(path, json.dumps(event.as_dict(), indent=2) + "\n")
        except FileExistsError:
            raise DatabaseDuplicateRecordError(event.as_json(), "events") from None
        oh.log_debug(f"Local database stored an events record at {path}")

    def log_metrics(self, metrics: Metrics) -> None:
        """Does nothing: the user creates ``metrics.txt`` in the run archive."""

    def log_completion(self, completion: Completion) -> None:
        record: dict = completion.as_dict()

        with self._transaction() as conn:
            try:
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
                )
            except DatabaseDuplicateRecordError:
                # A missing run fails the foreign key with the same exception as a
                # duplicate, so only now is it worth asking which one it was
                self._require_run(conn, completion.run_id)
                raise
        oh.log_debug(
            f"Local database at {self.path} stored completion "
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
            **dict(zip(LocalDatabase._RUN_FIELDS, fields)),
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
            f"Local database at {self.path} returned {len(runs)} runs "
            f"(start={start}, end={end}, application={application!r}, "
            f"test={test!r}, limit={limit})"
        )
        return runs

    def get_events(
        self,
        run_id: Union[UUID, str],
    ) -> List[Event]:
        archive: Optional[Path] = self._run_archive(run_id)
        if archive is None:
            return []

        events: List[Event] = []
        for path in (archive / self._EVENTS_DIR).glob("*.json"):
            try:
                name, state = path.stem.split("_")
                _to_event_name(name), _to_event_state(state)
            except ValueError:
                continue  # not the file of an event
            event = self._load_event(path, run_id)
            if event is not None:
                events.append(event)

        oh.log_debug(
            f"Local database found {len(events)} events for run {run_id} in {archive}"
        )
        return sort_events(events)

    def get_event(
        self,
        run_id: Union[UUID, str],
        name: Union[EventName, str],
        state: Union[EventState, str],
        path_to_run: Optional[Union[Path, str]] = None,
    ) -> Optional[Event]:
        name, state = _to_event_name(name), _to_event_state(state)
        archive: Optional[Path] = self._run_archive(run_id, path_to_run)
        if archive is None:
            return None
        return self._load_event(self._event_path(archive, name, state), run_id)

    def get_metrics(
        self,
        run_id: Union[UUID, str],
    ) -> Optional[Metrics]:
        """The values in ``metrics.txt``, or None if the run has no such file.
        The time of the metrics is when the file was last modified."""
        archive: Optional[Path] = self._run_archive(run_id)
        if archive is None:
            return None
        path: Path = archive / METRICS_FILENAME
        try:
            modified: float = path.stat().st_mtime
        except FileNotFoundError:
            return None
        return Metrics(
            run_id,
            parse_metrics(path),
            time_utc=datetime.fromtimestamp(modified, timezone.utc),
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

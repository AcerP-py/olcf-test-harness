import json
import os
from contextlib import suppress
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Set, TypeVar, Union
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
    Metrics,
    Run,
    _to_event_name,
    _to_event_state,
    _to_final_state,
    _to_uuid,
    sort_events,
    to_utc_datetime,
)

T = TypeVar("T")


class TextFileDatabase(DatabaseBackend):
    """Write-once, one-file-per-record backend.

    Layout, relative to the database directory::

        VERSION_<n>                            empty marker naming the version
        __records__/<prefix>/<run_id>/run.json                   the run
        __records__/<prefix>/<run_id>/events/<NAME>/<STATE>.json  one event
        __records__/<prefix>/<run_id>/metrics.json                the metrics
        __index_time_utc__/<UTC hour>/<run_id>   link to the run directory

    Every record is created with exclusive-create semantics at its final path and
    is never appended to, overwritten, or renamed.

    Because files are created in place, a process that dies mid-write can leave
    an empty or truncated file. Such a record is never repaired: a retry reports
    a duplicate. Reading such a record raises ``DatabaseCorruptedRecordError``.

    The prefix is the first two hex digits of the SHA-256 hash of the
    canonical run ID string.
    Run writes create the time index link before publishing the run record.
    """

    IS_READABLE: bool = True

    TFD_VERSION: int = 1

    # The version is recorded by the name of an empty marker file, e.g. VERSION_1
    _VERSION_PREFIX: str = "VERSION_"

    _RECORDS_DIR: str = "__records__"
    _RUN_FILE: str = "run.json"
    _METRICS_FILE: str = "metrics.json"
    _COMPLETION_FILE: str = "completion.json"
    _EVENTS_DIR: str = "events"
    _TIME_INDEX: str = "__index_time_utc__"
    _ENCODING: str = "utf-8"
    _EVENT_NAMES = {name.value: name for name in EventName}
    _EVENT_FILES = {f"{state.value}.json": state for state in EventState}

    # ------------------------------------------------------------------ setup

    def __init__(self):
        self.path: Path = Path(get_config().db_tf_path)
        self.path.mkdir(parents=True, exist_ok=True)

        self._check_tfd_version()
        oh.log_debug(
            f"Text file database ready at {self.path} (version {self.TFD_VERSION})"
        )

    def _check_tfd_version(self) -> None:
        """Create the version marker if absent; refuse a database of another version.

        Creating an empty file is a single atomic step, so there is no window in
        which another process can see a half-written version."""
        marker: str = f"{self._VERSION_PREFIX}{self.TFD_VERSION}"
        try:
            self._write_new(self.path.joinpath(marker), "")
        except FileExistsError:
            created = False
        else:
            created = True

        # Also catches a marker that another process created with another version
        found: list = sorted(
            p.name[len(self._VERSION_PREFIX) :]
            for p in self.path.glob(f"{self._VERSION_PREFIX}*")
        )
        if found != [str(self.TFD_VERSION)]:
            raise ValueError(
                f"supported TFD version is {self.TFD_VERSION!r}, "
                f"'{self.path}' is version {', '.join(found)!r}"
            )
        if created:
            oh.log_info(
                f"Initialized text file database at {self.path} "
                f"(version {self.TFD_VERSION})"
            )

    @classmethod
    def _run_prefix(cls, run_id: str) -> str:
        return sha256(run_id.encode(cls._ENCODING)).hexdigest()[:2]

    def _run_path(self, run_id: str) -> Path:
        return self.path / self._RECORDS_DIR / self._run_prefix(run_id) / run_id

    def _event_path(self, run_id: str, name: EventName, state: EventState) -> Path:
        return self._run_path(run_id).joinpath(
            self._EVENTS_DIR, name.value, f"{state.value}.json"
        )

    def _require_run(self, run_id: str) -> Path:
        """Return the run directory; the run exists once its run.json does."""
        run_path: Path = self._run_path(run_id)
        if not run_path.joinpath(self._RUN_FILE).is_file():
            raise DatabaseRunNotFoundError(run_id)
        return run_path

    @classmethod
    def _write_new(cls, path: Path, content: str) -> None:
        """Create `path` with `content`; raises FileExistsError if it exists."""
        with open(path, "x", encoding=cls._ENCODING) as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())

    @classmethod
    def _create(
        cls, path: Path, content: str, record_json: Callable[[], str], stream: str
    ) -> None:
        try:
            cls._write_new(path, content)
        except FileExistsError:
            raise DatabaseDuplicateRecordError(record_json(), stream) from None
        oh.log_debug(f"Text file database stored a {stream} record at {path}")

    @classmethod
    def _read_record(cls, path: Path) -> Optional[dict]:
        """The JSON object in `path`, None if there is no file.

        An empty or truncated file is left by a process that died mid-write."""
        try:
            text: str = path.read_text(encoding=cls._ENCODING)
        except FileNotFoundError:
            return None
        try:
            record = json.loads(text)
        except ValueError as e:
            raise DatabaseCorruptedRecordError(str(path), str(e)) from e
        if not isinstance(record, dict):
            raise DatabaseCorruptedRecordError(str(path), "not a JSON object")
        return record

    @classmethod
    def _load(cls, path: Path, build: Callable[[dict], T]) -> Optional[T]:
        """Build an object from the record in `path`, None if there is no file.

        A record that parses but does not describe a valid object is corrupt."""
        record: Optional[dict] = cls._read_record(path)
        if record is None:
            return None
        try:
            return build(record)
        except (ValueError, KeyError, TypeError) as e:
            raise DatabaseCorruptedRecordError(
                str(path), f"{type(e).__name__}: {e}"
            ) from e

    @staticmethod
    def _hour(moment: datetime) -> str:
        utc = to_utc_datetime(moment)
        return f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}T{utc.hour:02d}"

    @staticmethod
    def _sync_directory(path: Path) -> None:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _index_run(self, run: Run) -> None:
        run_id = str(run.run_id)
        # The hour bucket is two directories below the database root.
        target = Path("..") / ".." / self._run_path(run_id).relative_to(self.path)
        bucket = self.path / self._TIME_INDEX / self._hour(run.time_utc)
        bucket.mkdir(parents=True, exist_ok=True)
        # A concurrent writer or an earlier attempt may have created this entry.
        with suppress(FileExistsError):
            (bucket / run_id).symlink_to(target)
        self._sync_directory(bucket)
        self._sync_directory(bucket.parent)
        self._sync_directory(self.path)

    @staticmethod
    def _run_ids(names: Iterable[str]) -> Iterable[UUID]:
        for name in names:
            try:
                yield UUID(name)
            except ValueError:
                continue

    def _scan_run_ids(self) -> Iterable[UUID]:
        records = self.path / self._RECORDS_DIR
        for prefix in self._list_names(records):
            if len(prefix) != 2 or any(
                char not in "0123456789abcdef" for char in prefix
            ):
                continue
            for run_id in self._run_ids(self._list_names(records / prefix)):
                if self._run_prefix(str(run_id)) == prefix:
                    yield run_id

    def _indexed_run_names(
        self,
        start: Optional[datetime],
        end: Optional[datetime],
    ) -> Optional[Set[str]]:
        if start is None and end is None:
            return None
        first = self._hour(start) if start is not None else None
        last = self._hour(end) if end is not None else None
        time_root = self.path / self._TIME_INDEX
        matches: Set[str] = set()
        for hour in self._list_names(time_root):
            if first is not None and hour < first:
                continue
            if last is not None and hour > last:
                continue
            matches.update(self._list_names(time_root / hour))
        return matches

    def log_run(self, run: Run) -> None:
        record: dict = run.as_dict()
        run_path: Path = self._run_path(record["run_id"])
        run_file: Path = run_path / self._RUN_FILE

        # The run exists only once run.json does, so the duplicate check is on
        # run.json. If a previous call died after mkdir, a retry still succeeds.
        run_path.mkdir(parents=True, exist_ok=True)
        try:
            run_file.lstat()
        except FileNotFoundError:
            pass
        else:
            raise DatabaseDuplicateRecordError(run.as_json(), "runs")

        # Publish the index link first. A failed write may leave a link whose
        # run has no run.json, which queries skip.
        self._sync_directory(run_path.parent)
        self._sync_directory(run_path.parent.parent)
        self._index_run(run)
        self._create(
            run_file,
            json.dumps(record, indent=2),
            run.as_json,
            "runs",
        )

    def log_event(self, event: Event) -> None:
        record: dict = event.as_dict()
        run_path: Path = self._require_run(record["run_id"])

        event_dir: Path = run_path.joinpath(self._EVENTS_DIR, record["name"])
        event_dir.mkdir(parents=True, exist_ok=True)

        self._create(
            event_dir.joinpath(f"{record['state']}.json"),
            json.dumps(record, indent=2),
            event.as_json,
            "events",
        )

    def log_metrics(self, metrics: Metrics) -> None:
        record: dict = metrics.as_dict()
        run_path: Path = self._require_run(str(record.get("run_id")))

        self._create(
            run_path.joinpath(self._METRICS_FILE),
            json.dumps(record, indent=2),
            metrics.as_json,
            "metrics",
        )

    def log_completion(self, completion: Completion) -> None:
        record: dict = completion.as_dict()
        run_path: Path = self._require_run(record["run_id"])

        self._create(
            run_path.joinpath(self._COMPLETION_FILE),
            json.dumps(record, indent=2),
            completion.as_json,
            "completions",
        )

    def get_run(self, run_id: Union[UUID, str]) -> Optional[Run]:
        rid: str = str(_to_uuid(run_id))
        return self._load(
            self._run_path(rid).joinpath(self._RUN_FILE),
            lambda r: Run(
                r["application"],
                r["test"],
                r["path_to_test"],
                r["path_to_run"],
                r["path_to_build"],
                r["launch_user"],
                r["launch_host"],
                r["machine"],
                run_id=rid,
                time_utc=r["time_utc"],
                run_tag=r.get("run_tag"),
                scheduler=r.get("scheduler"),
                scheduler_account=r.get("scheduler_account"),
            ),
        )

    def get_runs(
        self,
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
        limit: Optional[int] = None,
        application: Optional[str] = None,
        test: Optional[str] = None,
    ) -> List[Run]:
        runs: List[Run] = []
        try:
            candidates = self._indexed_run_names(start, end)
        except OSError as error:
            oh.log_error(
                f"Text file database could not read the time index at {self.path}: {error}"
            )
            candidates = None
        run_ids = (
            self._scan_run_ids() if candidates is None else self._run_ids(candidates)
        )
        for run_id in run_ids:
            # None when a process died between making the directory and run.json
            run: Optional[Run] = self.get_run(run_id)
            if run is None:
                continue
            if start is not None and run.time_utc < start:
                continue
            if end is not None and run.time_utc > end:
                continue
            if application is not None and run.application != application:
                continue
            if test is not None and run.test != test:
                continue
            runs.append(run)

        # Run ids are not required to be UUID v7, so the names cannot give the order
        runs.sort(key=lambda r: (r.time_utc, str(r.run_id)), reverse=True)
        if limit is not None:
            runs = runs[:limit]
        oh.log_debug(
            f"Text file database at {self.path} returned {len(runs)} runs "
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
        rid: str = str(_to_uuid(run_id))
        event_name: EventName = _to_event_name(name)
        event_state: EventState = _to_event_state(state)
        return self._load(
            self._event_path(rid, event_name, event_state),
            lambda r: Event(
                rid,
                event_name,
                event_state,
                time_utc=r["time_utc"],
                details=r.get("details"),
            ),
        )

    @staticmethod
    def _list_names(path: Path) -> List[str]:
        try:
            return [entry.name for entry in path.iterdir()]
        except FileNotFoundError:
            return []

    def get_events(self, run_id: Union[UUID, str]) -> List[Event]:
        run_uuid = _to_uuid(run_id)
        event_root = self._run_path(str(run_uuid)).joinpath(self._EVENTS_DIR)
        events: List[Event] = []
        for directory in self._list_names(event_root):
            name = self._EVENT_NAMES.get(directory)
            if name is None:
                continue
            for filename in self._list_names(event_root / directory):
                state = self._EVENT_FILES.get(filename)
                if state is None:
                    continue
                event = self.get_event(run_uuid, name, state)
                if event is not None:
                    events.append(event)
        oh.log_debug(
            f"Text file database at {self.path} found {len(events)} events for run {run_id}"
        )
        return sort_events(events)

    def get_metrics(self, run_id: Union[UUID, str]) -> Optional[Metrics]:
        rid: str = str(_to_uuid(run_id))
        return self._load(
            self._run_path(rid).joinpath(self._METRICS_FILE),
            lambda r: Metrics(rid, r["metrics"], time_utc=r["time_utc"]),
        )

    def get_completion(self, run_id: Union[UUID, str]) -> Optional[Completion]:
        rid: str = str(_to_uuid(run_id))
        return self._load(
            self._run_path(rid).joinpath(self._COMPLETION_FILE),
            lambda r: Completion(
                rid,
                _to_final_state(r["final_state"]),
                time_utc=r["time_utc"],
                job_id=r.get("job_id"),
                exit_code=r.get("exit_code"),
            ),
        )

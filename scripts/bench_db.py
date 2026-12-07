#!/usr/bin/env python3
"""Stress-test an OTH database backend under concurrent writers.

Each worker simulates test runs: one run record, a STARTED and COMPLETED event
for each of the four stages, one completion and one metrics record (11 writes per
run). Each run has
a run archive, <path>.archive/<run_id>, which is where its events go if a backend
keeps them there. The report gives write throughput, latency percentiles and
errors, then reads every acknowledged record back through the backend to check
that none was lost. Each run also gets a metrics.txt, the way a user's test would,
which is what a backend that reads the metrics from the run archive finds.

Backends: local (--path is the SQLite file; events are files in the run archives).
To add one, subclass Backend below and register it in BACKENDS.

Single node, many processes (from the repository root). `run` wipes --path
first, so use a dedicated location:

    python -m scripts.bench_db run --backend local --path /lustre/me/bench/local.db \
        --processes 32 --runs 50

Many nodes, one shared database (what an HPC site actually looks like):

    python -m scripts.bench_db prepare --backend local --path /lustre/me/bench/local.db
    srun -N 8 --ntasks-per-node 16 python -m scripts.bench_db worker \
        --backend local --path /lustre/me/bench/local.db --runs 50
    python -m scripts.bench_db report --backend local --path /lustre/me/bench/local.db

`prepare` and `run` delete any previous database, run archives and worker results
at --path. `clean` deletes them without starting anything. Worker stats are
written to <path>.bench/.
"""

import argparse
import json
import os
import random
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from contextlib import closing, suppress
from pathlib import Path
from typing import Dict, List, Tuple

from oth.config import OthctlRuntimeConfig, set_config
from oth.db import (
    Completion,
    Event,
    EventName,
    EventState,
    FinalState,
    Metrics,
    Run,
)
from oth.db.local import LocalDatabase
from oth.db.schema import DatabaseBackend, DatabaseError, uuid7
from oth.libraries.output_hub import oh

STATES: Tuple[EventState, ...] = (EventState.STARTED, EventState.COMPLETED)
EVENTS_PER_RUN: int = len(EventName) * len(STATES)


LOG_LEVELS: Tuple[str, ...] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


# To add a backend, subclass Backend and add it to BACKENDS.
class Backend:
    """How the benchmark creates, wipes and inspects one kind of database."""

    key: str = ""
    prefix: str = ""  # config key prefix: OTHCTL_DB_<prefix>_*

    @classmethod
    def environ(cls, path: Path, log_level: str) -> Dict[str, str]:
        return {
            "OTHCTL_MACHINE": "minimal_machine",
            "OTHCTL_SCHEDULER_TYPE": "slurm",
            "OTHCTL_PATH_TO_TESTS": "/tmp/oth-tests",
            "OTHCTL_USE_CONFIG_FILE": "0",
            f"OTHCTL_DB_{cls.prefix}_PATH": str(path),
            "OTHCTL_LOG_LEVEL": log_level,
        }

    @classmethod
    def configure(cls, path: Path, log_level: str) -> None:
        """Load the config of this backend and turn OTH logging on."""
        cfg = OthctlRuntimeConfig(environ=cls.environ(path, log_level))
        set_config(cfg)
        oh.configure_from_config(cfg)

    @classmethod
    def open(cls, path: Path, log_level: str) -> DatabaseBackend:
        raise NotImplementedError

    @classmethod
    def wipe(cls, path: Path) -> None:
        raise NotImplementedError

    @classmethod
    def is_empty(cls, path: Path) -> bool:
        """True if nothing exists at path yet."""
        raise NotImplementedError

    @classmethod
    def integrity(cls, path: Path) -> List[str]:
        """Backend-specific problems found in the stored data (none is fine)."""
        return []


class LocalBackend(Backend):
    key = "local"
    prefix = "LOCAL"

    @classmethod
    def open(cls, path: Path, log_level: str) -> DatabaseBackend:
        cls.configure(path, log_level)
        return LocalDatabase()

    @classmethod
    def wipe(cls, path: Path) -> None:
        if path.is_dir():
            raise SystemExit(f"{path} is a directory; local needs a file path")
        # also the side files SQLite creates next to the database
        for suffix in ("", "-journal", "-wal", "-shm"):
            _unlink(Path(str(path) + suffix))

    @classmethod
    def is_empty(cls, path: Path) -> bool:
        return not path.exists()

    @classmethod
    def integrity(cls, path: Path) -> List[str]:
        with closing(sqlite3.connect(str(path))) as conn:
            result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        return [] if result == "ok" else [f"integrity_check: {result}"]


BACKENDS: Dict[str, type] = {b.key: b for b in (LocalBackend,)}


def _unlink(path: Path) -> None:
    # Path.unlink(missing_ok=) needs Python 3.8
    with suppress(FileNotFoundError):
        path.unlink()


def results_dir(path: Path) -> Path:
    return path.parent / (path.name + ".bench")


def archives_dir(path: Path) -> Path:
    """The run archives of the benchmark, one directory for each run."""
    return path.parent / (path.name + ".archive")


def wipe_all(backend: type, path: Path) -> None:
    backend.wipe(path)
    for directory in (archives_dir(path), results_dir(path)):
        if directory.is_dir():
            shutil.rmtree(str(directory))


def timed(latencies: List[float], errors: Counter, call, *args) -> bool:
    start = time.perf_counter()
    try:
        call(*args)
    except (DatabaseError, sqlite3.Error, OSError) as exc:
        errors[f"{type(exc).__name__}: {exc}"] += 1
        return False
    latencies.append(time.perf_counter() - start)
    return True


def worker(args: argparse.Namespace) -> None:
    label = f"{socket.gethostname()}-{os.getpid()}"
    latencies: List[float] = []
    errors: Counter = Counter()
    acked: List[Dict] = []

    wall_start = time.perf_counter()
    db = BACKENDS[args.backend].open(args.path, args.log_level)
    for _ in range(args.runs):
        # a random pause before each run keeps the workers from writing in lockstep,
        # and before the first run it staggers their start
        time.sleep(random.uniform(*args.think))
        run_id = uuid7()
        archive = archives_dir(args.path) / str(run_id)
        run = Run(
            "bench",
            "stress",
            "/src",
            archive,
            "/build",
            "u",
            label,
            "m",
            run_id=run_id,
        )
        if not timed(latencies, errors, db.log_run, run):
            continue  # without its run, the other writes would only fail
        entry = {
            "run_id": str(run.run_id),
            "events": 0,
            "completion": False,
            "metrics": False,
        }
        acked.append(entry)
        for name in EventName:
            for state in STATES:
                if timed(
                    latencies,
                    errors,
                    db.log_event,
                    Event(run.run_id, name, state),
                    archive,
                ):
                    entry["events"] += 1
        entry["completion"] = timed(
            latencies,
            errors,
            db.log_completion,
            Completion(run.run_id, FinalState.SUCCESSFUL, job_id="1", exit_code=0),
        )
        # The user's test makes the metrics file, which is not a write of the
        # database. The check then logs the metrics. That is a no-op for a backend
        # that reads the file, and a write for one that stores the metrics.
        archive.mkdir(parents=True, exist_ok=True)
        (archive / "metrics.txt").write_text("flops = 1.5e9\nseconds = 12.3\n")
        entry["metrics"] = timed(
            latencies,
            errors,
            db.log_metrics,
            Metrics(run.run_id, {"flops": 1.5e9, "seconds": 12.3}),
        )
    wall = time.perf_counter() - wall_start

    out = results_dir(args.path)
    out.mkdir(parents=True, exist_ok=True)
    (out / (label + ".json")).write_text(
        json.dumps(
            {
                "worker": label,
                "wall_s": wall,
                "latencies_s": latencies,
                "errors": dict(errors),
                "acked": acked,
            }
        )
    )


def percentile(sorted_values: List[float], pct: float) -> float:
    return sorted_values[min(len(sorted_values) - 1, int(len(sorted_values) * pct))]


def report(args: argparse.Namespace) -> int:
    backend = BACKENDS[args.backend]
    files = sorted(results_dir(args.path).glob("*.json"))
    if not files:
        print(f"No worker results in {results_dir(args.path)}")
        return 2

    latencies: List[float] = []
    errors: Counter = Counter()
    acked: List[Dict] = []
    wall = 0.0
    for file in files:
        stats = json.loads(file.read_text())
        latencies += stats["latencies_s"]
        errors.update(stats["errors"])
        acked += stats["acked"]
        wall = max(wall, stats["wall_s"])

    latencies.sort()
    print(f"backend        : {args.backend} ({args.path})")
    print(f"workers        : {len(files)}")
    print(f"writes ok      : {len(latencies)}")
    print(f"writes failed  : {sum(errors.values())}")
    print(f"slowest worker : {wall:.2f} s")
    print(f"throughput     : {len(latencies) / wall:.1f} writes/s (aggregate)")
    if latencies:
        print(
            "latency (ms)   : "
            + "  ".join(
                f"{label} {percentile(latencies, p) * 1000:.1f}"
                for label, p in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99))
            )
            + f"  max {latencies[-1] * 1000:.1f}"
        )
    for message, count in errors.most_common(5):
        print(f"  error x{count}: {message}")

    # Read back every acknowledged record through the backend itself
    problems: List[str] = backend.integrity(args.path)
    db = backend.open(args.path, args.log_level)
    missing = 0
    for entry in acked:
        if db.get_run(entry["run_id"]) is None:
            missing += 1
        missing += max(0, entry["events"] - len(db.get_events(entry["run_id"])))
        if entry["completion"] and db.get_completion(entry["run_id"]) is None:
            missing += 1
        if entry["metrics"] and db.get_metrics(entry["run_id"]) is None:
            missing += 1
    if missing:
        problems.append(f"{missing} acknowledged records are missing")
    if errors:
        problems.append("some writes raised errors")
    print(f"read back      : {len(acked)} runs checked, {missing} missing")
    print(
        "RESULT         : " + ("FAIL - " + "; ".join(problems) if problems else "PASS")
    )
    return 1 if problems else 0


def prepare(args: argparse.Namespace) -> int:
    wipe_all(BACKENDS[args.backend], args.path)
    args.path.parent.mkdir(parents=True, exist_ok=True)
    # The database is set up on first use. Do that once, so that the workers do
    # not all race to initialize it.
    BACKENDS[args.backend].open(args.path, args.log_level).get_runs(limit=1)
    return 0


def clean(args: argparse.Namespace) -> int:
    wipe_all(BACKENDS[args.backend], args.path)
    return 0


def run_local(args: argparse.Namespace) -> int:
    prepare(args)
    command = [
        sys.executable,
        "-m",
        "scripts.bench_db",
        "worker",
        "--backend",
        args.backend,
        "--path",
        str(args.path),
        "--log-level",
        args.log_level,
        "--runs",
        str(args.runs),
        "--think",
        str(args.think[0]),
        str(args.think[1]),
    ]
    procs = [subprocess.Popen(command) for _ in range(args.processes)]
    if any(proc.wait() != 0 for proc in procs):
        print("a worker crashed", file=sys.stderr)
    return report(args)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command")
    sub.required = True  # the required= keyword was added in Python 3.7
    for name, func, help_text in (
        ("run", run_local, "wipe, spawn local workers, then report"),
        ("prepare", prepare, "wipe and create an empty database"),
        ("worker", None, "one writer process (launch many, e.g. with srun)"),
        ("report", report, "aggregate worker results and verify the database"),
        ("clean", clean, "delete the database and worker results"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--backend", choices=sorted(BACKENDS), default="local")
        p.add_argument("--path", type=Path, required=True, help="database location")
        p.add_argument(
            "--log-level",
            choices=LOG_LEVELS,
            default="INFO",
            help="the level of OTH logging, which goes to the console",
        )
        if name in ("run", "worker"):
            p.add_argument("--runs", type=int, default=50, help="runs per worker")
            p.add_argument(
                "--think",
                type=float,
                nargs=2,
                metavar=("MIN", "MAX"),
                default=(0.0, 0.0),
                help="each worker sleeps a random MIN..MAX seconds before every run",
            )
        if name == "run":
            p.add_argument("--processes", type=int, default=16)
        p.set_defaults(func=func)

    args = parser.parse_args()
    args.path = args.path.resolve()
    if "think" in args and not 0 <= args.think[0] <= args.think[1]:
        parser.error("--think needs 0 <= MIN <= MAX")
    if args.command == "worker":
        worker(args)
        return 0
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

import argparse as ap
import re
import sys
from datetime import datetime, timedelta, timezone
from typing import List, Sequence

from oth.db import Event, Run, get_db_hub, job_id, run_status
from oth.libraries.output_hub import oh
from oth.libraries.output_hub.terminal import is_terminal

from .display import format_table, local_time

_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_DURATION = re.compile(r"^(\d+)([smhdw])$")


def duration(value: str) -> timedelta:
    """An argparse type for a span of time such as 90m, 12h or 7d."""
    match = _DURATION.match(value.strip())
    if match is None:
        raise ap.ArgumentTypeError(
            f"invalid duration {value!r}, expected a number and one of "
            f"s, m, h, d or w, for example 12h"
        )
    return timedelta(seconds=int(match.group(1)) * _UNIT_SECONDS[match.group(2)])


_GREEN, _RED, _YELLOW, _RESET = "\033[1;32m", "\033[1;31m", "\033[1;33m", "\033[0m"


def _color_label(label: str) -> str:
    if label == "COMPLETED":
        color = _GREEN
    elif label.startswith("FAILED"):
        color = _RED
    else:
        color = _YELLOW
    return f"{color}{label}{_RESET}"


def status(args: ap.Namespace) -> None:
    db = get_db_hub()
    now = datetime.now(timezone.utc)

    # --limit is applied after the status filter, so it is not passed to the database
    runs: List[Run] = db.get_runs(
        start=now - args.start,
        end=now - args.end,
        application=args.application,
        test=args.test,
    )

    rows: List[Sequence[str]] = []
    for run in runs:
        events: List[Event] = db.get_events(run.run_id)
        label, finished = run_status(events)
        if args.not_complete and finished:
            continue
        if args.not_ok and label == "COMPLETED":
            continue
        rows.append(
            (
                str(run.run_id),
                run.application,
                run.test,
                local_time(run.occurred_at),
                label,
                run.scheduler or "-",
                job_id(events) or "-",
            )
        )

    if not rows:
        oh.print("No runs found.")
        return

    shown = rows[: args.limit]
    if is_terminal(sys.stdout):
        shown = [(*row[:4], _color_label(row[4]), *row[5:]) for row in shown]
    oh.print(
        format_table(
            ("RUN ID", "APPLICATION", "TEST", "STARTED", "STATUS", "SCHEDULER", "JOB"),
            shown,
        )
    )
    if len(shown) < len(rows):
        oh.print(
            f"\nShowing {len(shown)} of {len(rows)} runs, use --limit to see more."
        )

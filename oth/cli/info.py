import argparse as ap
import json
import sys
from typing import List, Optional
from uuid import UUID

from oth.db import Event, Metrics, Run, get_db_hub, job_id, run_status
from oth.libraries.output_hub import oh

from .display import format_table, local_time


def info(args: ap.Namespace) -> None:
    try:
        run_id: UUID = UUID(args.run_id)
    except ValueError:
        sys.exit(f"othctl info: {args.run_id!r} is not a valid run id (a UUID)")

    db = get_db_hub()
    run: Optional[Run] = db.get_run(run_id)
    if run is None:
        sys.exit(f"othctl info: no run '{run_id}' in the database")

    events: List[Event] = db.get_events(run_id)
    metrics: Optional[Metrics] = (
        db.get_metrics(run_id) if args.json or args.all else None
    )
    label, finished = run_status(events)

    if args.json:
        report = {
            "run": run.as_dict(),
            "status": label,
            "finished": finished,
            "events": [event.as_dict() for event in events],
            "metrics": None if metrics is None else metrics.as_dict(),
        }
        oh.print(json.dumps(report, indent=2))
        return

    oh.print(f"Run ID:       {run.run_id}")
    oh.print(f"Application:  {run.application}")
    oh.print(f"Test:         {run.test}")
    oh.print(f"Status:       {label}")
    if not args.all:
        return

    oh.print(f"Started:      {local_time(run.time_utc)}")
    oh.print(f"Scheduler:    {run.scheduler or '-'}")
    oh.print(f"Job ID:       {job_id(events) or '-'}")
    oh.print(f"Run tag:      {run.run_tag or '-'}")
    oh.print(f"User:         {run.launch_user}")
    oh.print(f"Host:         {run.launch_host}")
    oh.print(f"Machine:      {run.machine}")
    oh.print(f"Account:      {run.scheduler_account or '-'}")
    oh.print(f"Test path:    {run.path_to_test}")
    oh.print(f"Run path:     {run.path_to_run}")
    oh.print(f"Build path:   {run.path_to_build}")

    oh.print("\nEvents:")
    if events:
        oh.print(
            format_table(
                ("TIME", "EVENT", "STATE", "DETAILS"),
                [
                    (
                        local_time(e.time_utc),
                        e.name.value,
                        e.state.value,
                        "-" if e.details is None else json.dumps(e.details),
                    )
                    for e in events
                ],
            )
        )
    else:
        oh.print("  none")

    oh.print("\nMetrics:")
    if metrics is None or not metrics.metrics:
        oh.print("  none")
    else:
        width: int = max(len(key) for key in metrics.metrics)
        for key in sorted(metrics.metrics):
            oh.print(f"  {key.ljust(width)} = {metrics.metrics[key]}")

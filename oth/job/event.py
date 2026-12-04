"""Log one event of a run to the database, from inside a batch job.

    python -m oth.job.event --run-id ID --name EXECUTE --state STARTED
    python -m oth.job.event --run-id ID --name EXECUTE --state FAILED \
        --details '{"exit_code": 3}'
"""

import argparse as ap
import json
import sys
from pathlib import Path
from typing import List, Optional

from oth.config import init_config
from oth.db import Event, EventName, EventState, get_db_hub
from oth.job import run_id
from oth.libraries import event_files
from oth.libraries.layout_of_apps_directory import AppTestLayout
from oth.libraries.output_hub import oh


def details_object(text: str) -> dict:
    """An argparse type for a JSON object."""
    try:
        value = json.loads(text)
    except ValueError as e:
        raise ap.ArgumentTypeError(f"not valid JSON: {e}") from None
    if not isinstance(value, dict):
        raise ap.ArgumentTypeError("must be a JSON object")
    return value


def main(argv: Optional[List[str]] = None) -> int:
    parser = ap.ArgumentParser(description="Log an event of a run to the database.")
    parser.add_argument(
        "--run-id", type=run_id, required=True, help="the id of the run (a UUID)"
    )
    parser.add_argument(
        "--name", required=True, choices=[n.value for n in EventName], help="event name"
    )
    parser.add_argument(
        "--state",
        required=True,
        choices=[s.value for s in EventState],
        help="event state",
    )
    parser.add_argument(
        "--details", type=details_object, help="a JSON object with details"
    )
    parser.add_argument(
        "--path-to-run",
        type=Path,
        help="the run archive of the run, to write the event file when the run "
        "is not in a database",
    )
    args = parser.parse_args(argv)

    cfg = init_config()
    oh.configure_from_config(cfg)
    db = get_db_hub()

    run = db.get_run(args.run_id)
    path_to_run = args.path_to_run or (None if run is None else run.path_to_run)

    # Share the log file of the run, when the run archive is known
    if path_to_run is not None:
        oh.configure(
            log_file=str(
                Path(
                    path_to_run,
                    AppTestLayout.test_logfile_dirname,
                    AppTestLayout.app_logger_filename,
                )
            ),
            console_log_level="WARNING",
            file_log_level="INFO",
        )

    try:
        event_files.log_event(
            Event(
                args.run_id,
                EventName(args.name),
                EventState(args.state),
                details=args.details,
            ),
            path_to_run,
        )
    except (TypeError, ValueError) as e:
        oh.log_error(f"The event is not logged to the database: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

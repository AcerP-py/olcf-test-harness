#!/usr/bin/env python3

import argparse
import os
import sys
from pathlib import Path

prefix = Path(__file__).resolve().parent.parent.parent
sys.path = [str(prefix)] + sys.path

from oth.config import init_config
from oth.libraries.layout_of_apps_directory import (
    get_layout_from_scriptdir,
    get_path_to_logfile_from_scriptdir,
)
from oth.libraries.output_hub import oh
from oth.libraries.status_file import StatusFile
from oth.libraries.status_file_factory import StatusFileFactory
from oth.libraries.subtest_factory import SubtestFactory

if __name__ == "__main__":

    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description="Logs the current time to the appropriate status execution log file.",
    )
    parser.add_argument(
        "--scriptsdir",
        type=str,
        required=True,
        help="The location of the test scripts directory. Must be an absolute path.",
    )
    parser.add_argument(
        "--uniqueid", type=str, required=True, help="The unique id of the test."
    )
    parser.add_argument(
        "--mode",
        required=True,
        choices=("start", "final"),
        help="Used to decide to where log the current time the start or final execution log file",
    )
    args: argparse.Namespace = parser.parse_args()

    init_config()

    # Change to the scripts directory of the test
    cwd = os.getcwd()
    if cwd != args.scriptsdir:
        os.chdir(args.scriptsdir)

    # Log to the log file of this test
    oh.configure(
        log_file=get_path_to_logfile_from_scriptdir(args.scriptsdir, args.uniqueid),
        console_log_level="WARNING",
        file_log_level="INFO",
    )

    # Get status file
    (apps_root, app, test) = get_layout_from_scriptdir(args.scriptsdir)
    apptest = SubtestFactory.make_subtest(
        name_of_application=app, name_of_subtest=test, tag=args.uniqueid
    )
    jstatus = StatusFileFactory.create(
        path_to_status_file=apptest.get_path_to_status_file()
    )
    jstatus.initialize_subtest(None, args.uniqueid)

    # Log the appropriate event to the status file
    if args.mode == "start":
        jstatus.log_event(StatusFile.EVENT_BINARY_EXECUTE_START)
    else:
        jstatus.log_event(StatusFile.EVENT_BINARY_EXECUTE_END)

    # Change back to the starting directory of the test
    if cwd != args.scriptsdir:
        os.chdir(cwd)

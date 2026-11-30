#!/usr/bin/env python3

import argparse
import os
import sys
from pathlib import Path

prefix = Path(__file__).resolve().parent.parent.parent
sys.path = [str(prefix)] + sys.path

from oth.config import init_config
from oth.libraries.layout_of_apps_directory import get_layout_from_scriptdir
from oth.libraries.output_hub import oh
from oth.libraries.test_driver import run_test

if __name__ == "__main__":

    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description="Application Test Driver", allow_abbrev=False
    )
    parser.add_argument(
        "-b", "--build", action="store_true", help="Build the application test"
    )
    parser.add_argument(
        "-sb",
        "--separate-build-stdio",
        action="store_true",
        help="Separate the stdout and stderr of a build",
    )
    parser.add_argument(
        "-c",
        "--check",
        action="store_true",
        help="Check the application test results",
    )
    parser.add_argument(
        "-C",
        "--configfile",
        required=False,
        type=str,
        help="Configuration file name (default: %(default)s)",
    )
    parser.add_argument(
        "-d",
        "--scriptsdir",
        default=os.getcwd(),
        help="Provide full path to app/test/Scripts directory (default: current working directory)",
    )
    parser.add_argument("-i", "--uniqueid", help="Use previously generated unique id")
    parser.add_argument(
        "-l",
        "--launchid",
        required=False,
        type=str,
        help="Annotate test status with given harness launch id",
    )
    parser.add_argument(
        "--loglevel",
        default="WARNING",
        choices=[
            "NOTSET", "notset", "DEBUG", "debug", "INFO", "info",
            "WARNING", "warning", "ERROR", "error", "CRITICAL", "critical",
        ],
        help="Control the level of information printed to stdout.",
    )
    parser.add_argument(
        "-r",
        "--resubmit",
        action="store",
        nargs="?",
        type=int,
        const=-1,
        default=-1,
        help="Have the application test batch script resubmit itself, optionally for a total submission count of N. Leave off N for infinite submissions.",
    )
    parser.add_argument(
        "-s",
        "--submit",
        action="store_true",
        help="Submit the application test batch script",
    )
    args: argparse.Namespace = parser.parse_args()

    oh.configure_from_config(init_config(config_file=args.configfile))
    oh.configure(
        console_log_level=args.loglevel,
        file_log_level=args.loglevel,
    )

    (_, app, test) = get_layout_from_scriptdir(args.scriptsdir)

    sys.exit(
        run_test(
            app,
            test,
            build=args.build,
            submit=args.submit,
            check=args.check,
            resubmit=args.resubmit,
            launch_id=args.launchid,
            unique_id=args.uniqueid,
            separate_build_stdio=args.separate_build_stdio,
        )
    )

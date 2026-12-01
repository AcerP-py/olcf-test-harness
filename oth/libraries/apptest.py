#! /usr/bin/env python3

""" The apptest module encapsulates the application-test directory structure layout.

"""

# Python package imports
import shlex
import time
from datetime import datetime
import os
import sys
import copy
from types import *
from pathlib import Path

# NCCS Test Harness Package Imports
from oth.config import get_config
from oth.libraries.output_hub import oh
from oth.libraries.harness_internal_config import harness_modes
from oth.libraries.base_apptest import base_apptest
from oth.libraries.base_apptest import BaseApptestError
from oth.libraries.layout_of_apps_directory import apptest_layout
from oth.libraries.repositories import create_repository, get_type_of_repository
from oth.db import EventName, EventState, get_db_hub

from oth.libraries.oth_database_loggers.oth_database_logger import OthDatabaseLogger

# The value of a field that has none, as in the database loggers
NO_VALUE = '[NO_VALUE]'

#
# Inherits "apptest_layout".
#
class subtest(base_apptest, apptest_layout):
    """
    An instantiation of a single app+test to run.
    The class is derived from classes base_apptest and apptest_layout.
    """

    def __init__(self,
                 name_of_application=None,
                 name_of_subtest=None,
                 number_of_iterations=-1,
                 tag=None,
                 db_logger=None):

        # Ensure that tag is not None.
        if (tag == None):
            keywords = {"timestamp" : tag}
            message = "The argument tag must not be None."
            raise ApptestImproperInstantiationError(message,keywords)

        base_apptest.__init__(self,
                              name_of_application,
                              name_of_subtest,
                              get_config().path_to_tests,
                              tag)

        apptest_layout.__init__(self,
                                get_config().path_to_tests,
                                name_of_application,
                                name_of_subtest,
                                harness_id=tag)

        self.__number_of_iterations = -1

        if db_logger == None:
            self.__db_logger = OthDatabaseLogger()
        else:
            self.__db_logger = db_logger

    #@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
    #                                                                 @
    # Public methods.                                                 @
    #                                                                 @
    #@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@

    def doTasks(self,
                tasks=None,
                test_checkout_lock=None,
                stdout_stderr=None,
                separate_build_stdio=False,
                reuse_first_build=False,
                reuse_build_from_id=None):
        """
        :param list_of_string my_tasks: A list of the strings
                                        where each element is an application
                                        harness task to be preformed on this app/test
        """

        if tasks != None:
            tasks = copy.deepcopy(tasks)

        message = "In {app1}  {test1} doing {task1}".format(app1=self.getNameOfApplication(),
                                                                test1=self.getNameOfSubtest(),
                                                                task1=tasks)
        oh.log_info(message)

        for harness_task in tasks:
            if harness_task == harness_modes.checkout:
                if test_checkout_lock:
                    test_checkout_lock.acquire()

                repository_type = get_type_of_repository()
                name_of_application = self.getNameOfApplication()

                my_repository = create_repository(repository_type, name_of_application)

                oh.log_info("Start of cloning repository")
                destination = Path(self.getLocalPathToTests())

                exit_code = my_repository.clone(destination)

                oh.log_info("End of cloning repository")

                if test_checkout_lock:
                    test_checkout_lock.release()

                if exit_code:
                    return 1

            else:
                if not self.check_paths():
                    oh.log_error(f"Aborting task {harness_task}. Could not find all required paths.")
                    message = "Could not find all required paths on the file system for application {app1}, test {test1}.".format(app1=self.getNameOfApplication(),
                                                                                                                                test1=self.getNameOfSubtest())
                    return 1
                if harness_task == harness_modes.starttest:
                    message = "Start of starting test."
                    oh.log_info(message)

                    exit_code = self._start_test(stdout_stderr, separate_build_stdio=separate_build_stdio, reuse_first_build=reuse_first_build, reuse_build_from_id=reuse_build_from_id)

                    message = "End of starting test"
                    oh.log_info(message)

                    if exit_code:
                        return 1

                elif harness_task == harness_modes.stoptest:
                    self._stop_test()

    def run_db_extensions(self):
        """ Public method for the _run_db_extensions function """
        return self._run_db_extensions()

    #@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
    #                                                                 @
    # End of public methods.                                          @
    #                                                                 @
    #@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@


    #@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
    #                                                                 @
    # Private methods.                                                @
    #                                                                 @
    #@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
    def _start_test(self,
                    stdout_stderr,
                    separate_build_stdio=False,
                    reuse_first_build=False,
                    reuse_build_from_id=None):

        # If the file kill file exits then remove it.
        pathtokillfile = self.get_path_to_kill_file()
        if os.path.lexists(pathtokillfile):
            os.remove(pathtokillfile)

        # if reusing first build & OTHCTL_REUSE_BUILD_FROM not already set, set it
        if reuse_first_build:
            if not get_config().reuse_build_from:
                # Set a dummy value so that the test driver knows to update the value
                get_config().set_config_override("reuse_build_from", "SETME")
                # LEGACY: the submitted job reads this from the environment.
                os.environ["OTHCTL_REUSE_BUILD_FROM"] = "SETME"

        # if reusing first build & OTHCTL_REUSE_BUILD_FROM not already set, set it
        if reuse_build_from_id:
            # Check if test_id exists in Run_Archive
            target_build_runarchive_path = os.path.join(self.get_path_to_test(), self.test_run_archive_dirname, reuse_build_from_id)
            if not Path(target_build_runarchive_path).exists():
                oh.log_critical(f"Could not find test_id {reuse_build_from_id} in {target_build_runarchive_path}.")
                return 1
            # Check if build_directory from test_id still exists
            target_builddir_path = os.path.realpath(os.path.join(target_build_runarchive_path, self.test_build_dirname))
            if not Path(target_builddir_path).exists():
                oh.log_critical(f"Could not find build_directory from test_id {reuse_build_from_id} in {target_builddir_path}.")
                return 1
            # if all checks pass, we're good to set it
            get_config().set_config_override("reuse_build_from", target_builddir_path)
            # LEGACY: see the note above; the submitted job reads this from the environment.
            os.environ["OTHCTL_REUSE_BUILD_FROM"] = target_builddir_path
            oh.log_info(f"Re-using build from test_id {reuse_build_from_id}, found in {target_builddir_path}.")

        # Imported here because the test driver itself creates subtests
        from oth.libraries.test_driver import run_test

        # This will automatically build & submit
        exit_status = run_test(self.getNameOfApplication(),
                               self.getNameOfSubtest(),
                               separate_build_stdio=separate_build_stdio)
        if exit_status > 0:
            oh.log_critical(f"Starting the test has failed with exit value {exit_status}.")
            return 1
        oh.log_info("The test has been started sucessfully.")

    def _stop_test(self):
        pathtokillfile = self.get_path_to_kill_file()
        with open(pathtokillfile,"w") as kill_file:
            kill_file.write("")

        message =  "The kill file '{filename}' has been created.\n".format(filename=pathtokillfile)
        oh.log_info(message)

    def _run_db_extensions(self):
        """
        Enables the harness database logging extensions for Metrics and Node Health
        """
        currentdir = os.getcwd()
        oh.log_debug(f"Current directory in apptest: {currentdir}")
        runarchive_dir = self.get_path_to_runarchive()
        os.chdir(runarchive_dir)
        oh.log_info(f"Starting the harness database extensions in apptest: {os.getcwd()}")

        machine_name = get_config().machine_name

        job_id = self._get_job_id()

        test_info = {
            'app': self.getNameOfApplication(),
            'test': self.getNameOfSubtest(),
            'runtag': get_config().system_log_tag,
            'machine': machine_name,
            'test_id': self.get_harness_id(),
            'event_time': self._get_event_time(EventName.CHECK, EventState.STARTED),
            'job_id': job_id
        }

        success_log = 0
        failed_log = 0

        metrics = self._get_metrics()

        if len(metrics) == 0:
            oh.log_info("No metrics found to log to influxDB")
        else:
            metrics[f'{test_info["app"]}-{test_info["test"]}-build_time'] = str(self._get_build_time())
            metrics[f'{test_info["app"]}-{test_info["test"]}-execution_time'] = str(self._get_execution_time())
            if float(metrics[f'{test_info["app"]}-{test_info["test"]}-build_time']) < 0:
                oh.log_error(f"Invalid build time for jobID {test_info['test_id']}.")
                do_log_metric = False
            elif float(metrics[f'{test_info["app"]}-{test_info["test"]}-execution_time']) < 0:
                oh.log_error(f"Invalid execution time for jobID {test_info['test_id']}.")
                do_log_metric = False
            elif self.__db_logger.log_metrics(test_info, metrics):
                success_log += 1
                oh.log_debug(f"Successfully logged {len(metrics)} metrics to all databases.")
            else:
                failed_log += 1
                oh.log_warning("Logging metrics failed to log to at least one database.")
    
        # add node-based health checking
        node_healths = self._get_node_health()
        oh.log_debug(f"Found {len(node_healths)} nodes reported for node health")
        if len(node_healths) > 0:
            if not self.__db_logger.log_node_health(test_info, node_healths):
                failed_log += 1
                oh.log_warning("Logging node_health failed to log to at least one database.")
            else:
                success_log += 1
                oh.log_debug(f"Successfully logged {len(node_healths)} node health results to all databases.")

        os.chdir(currentdir)
        return failed_log == 0

    def _get_job_id(self):
        """ The scheduler job id from the SUBMIT event, or NO_VALUE if there is none.

        Runs that are not submitted to a scheduler, such as local runs, have none. """
        event = get_db_hub().get_event(self.get_harness_id(), EventName.SUBMIT, EventState.COMPLETED)
        if event is None or not event.details or 'job_id' not in event.details:
            return NO_VALUE
        return str(event.details['job_id'])

    def _get_build_time(self):
        """ Seconds from the start to the end of the build, or -1 if not recorded """
        return self._get_duration(EventName.BUILD)

    def _get_execution_time(self):
        """ Seconds from the start to the end of the execution, or -1 if not recorded """
        return self._get_duration(EventName.EXECUTE)

    def _get_event_time(self, name, state):
        """ The time of an event, or -1 if it is not recorded.

        The database keeps UTC. The database loggers expect the local time, as an
        ISO string without a time zone. """
        run_id = self.get_harness_id()
        event = get_db_hub().get_event(run_id, name, state)
        if event is None:
            oh.log_warning(f"Couldn't find event {name.value} {state.value} of run {run_id} in the database.")
            return -1
        return event.occurred_at.astimezone().strftime("%Y-%m-%dT%H:%M:%S.%f")

    def _get_duration(self, name):
        """ Seconds from the start of an activity to its end, or -1 if either is not recorded """
        db = get_db_hub()
        run_id = self.get_harness_id()

        start = db.get_event(run_id, name, EventState.STARTED)
        # The activity ended either way
        end = db.get_event(run_id, name, EventState.COMPLETED)
        if end is None:
            end = db.get_event(run_id, name, EventState.FAILED)

        if start is None or end is None:
            oh.log_warning(f"Couldn't find the start and the end of {name.value} of run {run_id} in the database.")
            return -1
        return (end.occurred_at - start.occurred_at).total_seconds()

    def _get_metrics(self):
        """ Parse the metrics.txt file for InfluxDB reporting """
        metrics = {}
        app_name = self.getNameOfApplication()
        test_name = self.getNameOfSubtest()
        if not Path('metrics.txt').is_file():
            oh.log_warning("File metrics.txt not found")
            return metrics
        with open('metrics.txt', 'r') as metric_f:
            # Each line is in format "metric = value" (space around '=' optional)
            # All whitespace in metric name will be replaced with underscores
            for line in metric_f:
                # Allows comment lines
                if not line[0] == '#':
                    line_splt = line.split('=')
                    if len(line_splt) == 2:
                        # Replace spaces with underscores, and strip whitespace before/after
                        line_splt[0] = line_splt[0].strip().replace(' ', '_')
                        if len(line_splt[0]) == 0:
                            oh.log_warning(f"Skipping line with no metric name: {line.strip()}")
                            continue
                        metric_name = f"{app_name}-{test_name}-{line_splt[0]}"
                        # if it's not numeric, replace spaces with underscores and wrap in quotes
                        line_splt[1] = line_splt[1].strip()
                        if len(line_splt[1]) == 0:
                            oh.log_warning(f"Skipping metric with no value: {line_splt[0]}")
                            continue
                        metrics[metric_name] = str(line_splt[1])
                    else:
                        oh.log_error(f"Found a line in metrics.txt with 0 or >1 equals signs:\n{line.strip()}")
        return metrics

    def _get_node_health(self):
        """ Parse the nodecheck.txt file for InfluxDB reporting """
        node_healths = {}
        node_name_list = []
        app_name = self.getNameOfApplication()
        test_name = self.getNameOfSubtest()

        if not Path('nodecheck.txt').is_file():
            oh.log_info("File nodecheck.txt not found.")
            return node_healths
        oh.log_debug("Processing file nodecheck.txt.")
        # Add additional desired statuses here and in the below for-loop
        status_decoder = {
            'FAILED': ['FAILED', 'FAIL', 'BAD'],
            'SUCCESS': ['OK', 'SUCCESS', 'GOOD', 'PASS', 'PASSED'],
            'HW-FAIL': ['INCORRECT', 'HW-FAIL'],
            'PERF-FAIL': ['PERF', 'PERF-FAIL']
        }
        with open('nodecheck.txt', 'r') as nodes_f:
            # Each line is in format <nodename> <state> <msg>
            for line in nodes_f:
                # Allows comment lines
                if not line[0] == '#':
                    line_splt = line.strip().split()
                    if not len(line_splt) >= 2:
                        oh.log_error(f"Invalid line in nodecheck.txt: {line}. Skipping.")
                        continue
                    node_name = line_splt[0]
                    if node_name in node_name_list:
                        oh.log_error(f"Found node name already present in the node_health results: {node_name}. Overwriting.")
                    else:
                        node_name_list.append(node_name)
                    node_healths[node_name] = {}
                    # Add additional statuses here
                    for status_string in status_decoder.keys():
                        if line_splt[1].upper() in status_decoder[status_string]:
                            node_healths[node_name]['status'] = status_string
                            break
                    if not 'status' in node_healths[node_name]:
                        oh.log_error(f"Could not identify the status given the status string {line_splt[1]}. Skipping {node_name}.")
                        node_healths.pop(node_name)
                    node_healths[node_name]['message'] = ''
                    if len(line_splt) >= 3:
                        node_healths[node_name]['message'] = ' '.join(line_splt[2:])
        return node_healths

    #@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
    #                                                                 @
    # End of private methods.                                         @
    #                                                                 @
    #@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@

class ApptestImproperInstantiationError(BaseApptestError):
    """Raised when the class subtest is instantiated with improper parameters."""
    def __init__(self,
                 message,
                 args):
        self.__message = message
        self.__args = args
        return

    @property
    def message(self):
        return self.__message

def do_application_tasks(app_test,
                         tasks,
                         stdout_stderr,
                         separate_build_stdio=False,
                         reuse_first_build=False,
                         reuse_build_from_id=None):
    oh.print(f"Starting tasks for {app_test.getNameOfApplication()}.{app_test.getNameOfSubtest()}: {tasks}")

    # Non-zero exit status is failure
    if app_test.doTasks(tasks=tasks,
                        stdout_stderr=stdout_stderr,
                        separate_build_stdio=separate_build_stdio,
                        reuse_first_build=reuse_first_build,
                        reuse_build_from_id=reuse_build_from_id):
        return False
    return True

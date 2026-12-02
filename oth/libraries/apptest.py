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
                 tag=None):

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

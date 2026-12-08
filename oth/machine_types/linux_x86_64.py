#!/usr/bin/env python3

# %Authors%

# Python imports.
import sys
import os
import shlex
import subprocess
import time
import re
from pathlib import Path

# Local imports.
from oth.libraries.job_commands import (
    check_run_command,
    command_prefix,
    log_execute_end,
    log_execute_start,
)
from oth.libraries.output_hub import oh
from oth.machine_types.base_machine import BaseMachine
from oth.libraries.rgt_test import RgtTest

class Linux_x86_64(BaseMachine):

    def __init__(self,
                 name='Linux x86_64',
                 scheduler=None,
                 apptest=None,
                 separate_build_stdio=False):

        # process test input file. The subtest knows the path to the
        # the test input file.
        path_to_test_input_file = apptest.path_of_test_input_file_ini
        using_yaml = False
        # if ini does not exist, try yaml
        if not Path(path_to_test_input_file).is_file():
            path_to_test_input_file = apptest.path_of_test_input_file_yaml
            using_yaml = True

        # Now tell the base machine if it needs a jinja template or not
        BaseMachine.__init__(self,
                             name=name,
                             scheduler_type=scheduler,
                             apptest=apptest,
                             separate_build_stdio=separate_build_stdio,
                             use_jinja2=using_yaml)

        self._rgt_test = RgtTest(path_to_test_input_file)
        self._rgt_test.read_input_file()

        # Add test parameters needed by the harness
        harness_parameters = {}
        harness_parameters['results_dir'] = self.apptest.get_path_to_runarchive()
        harness_parameters['working_dir'] = self.apptest.get_path_to_workspace_run()
        harness_parameters['build_dir'] = self.apptest.get_path_to_workspace_build()
        harness_parameters['scripts_dir'] = self.apptest.get_path_to_scripts()
        harness_parameters['harness_id'] = self.apptest.get_harness_id()
        prefix = command_prefix()
        run_id = self.apptest.get_harness_id()
        run_archive = self.apptest.get_path_to_runarchive()
        harness_parameters['log_execute_start'] = log_execute_start(run_id, prefix, run_archive)
        harness_parameters['log_execute_end'] = log_execute_end(run_id, prefix, run_archive)
        harness_parameters['check_run'] = check_run_command(
            run_id, prefix, self.apptest.get_path_to_test(), run_archive
        )
        self._rgt_test.harness_parameters.update(harness_parameters)
        self._rgt_test.print_test_parameters()

    @property
    def test_config(self):
        return self._rgt_test

    #-----------------------------------------------------
    #                                                    -
    # Private methods                                    -
    #                                                    -
    #-----------------------------------------------------

if __name__ == "__main__":
    oh.print('This is the Linux x86_64 class')

"""Builds, submits, and/or checks one instance of an application test."""

import os
import shutil
from pathlib import Path
from uuid import UUID

# Harness imports
from oth.config import get_config
from oth.db import Event, EventName, EventState, Run, get_db_hub
from oth.libraries import rgt_utilities
from oth.libraries.layout_of_apps_directory import apptest_layout as layout
from oth.libraries.layout_of_apps_directory import get_path_to_logfile_from_scriptdir
from oth.libraries.output_hub import oh
from oth.libraries.subtest_factory import SubtestFactory
from oth.machine_types.machine_factory import MachineFactory


def read_job_file(test_status_dir):
    """ Read test_status_dir/job_id.txt to get job id """
    job_id = "0"
    fpath = os.path.join(test_status_dir, layout.job_id_filename)
    if Path(fpath).exists():
        jfile = open(fpath, "r")
        job_line = jfile.readline()
        jfile.close()
        job_id = str.strip(job_line)
    return job_id

def run_actions(apptest,
                run_id,
                actions,
                separate_build_stdio=False,
                new_run=False):
    """
    Generates and executes scripts to build, submit, and check a test,
    as selected by actions. Returns the exit value of each action.

    This function uses the machine_types library.

    """
    status_dir = apptest.get_path_to_status()
    ra_dir = apptest.get_path_to_runarchive()
    db = get_db_hub()

    # Instantiate the machine for this computer.
    mymachine = MachineFactory.create_machine(apptest, separate_build_stdio=separate_build_stdio)

    # If the test needs to be run in serial outside of the scheduler, do that now
    if mymachine.test_config.get_run_local():
        actions['build'] = True
        actions['submit'] = False
        actions['run_local'] = True
        actions['check'] = True
        actions['resubmit'] = False

    # A run is logged once, when it is created. Later invocations on the same
    # unique id, for example the check run by the batch script, only log events.
    if new_run:
        try:
            db.log_run(Run(application=apptest.getNameOfApplication(),
                           test=apptest.getNameOfSubtest(),
                           path_to_application=apptest.get_path_to_source(),
                           path_to_run=apptest.get_path_to_runarchive(),
                           run_id=run_id,
                           scheduler=None if actions['run_local'] else get_config().scheduler_type))
        except ValueError as e:
            oh.log_error(f"The run is not logged to the database: {e}")

    #-----------------------------------------------------
    # In this section we build the binary.               -
    #                                                    -
    #-----------------------------------------------------
    build_exit_value = 0
    if actions['build']:
        # Build the executable for this test on the specified machine
        scripts_dir = os.getcwd()
        db.log_event(Event(run_id, EventName.BUILD, EventState.STARTED))
        try:
            build_exit_value = mymachine.build_executable()
        except KeyboardInterrupt:
            oh.log_critical("Detected CTRL+C, aborting build.")
            os.chdir(scripts_dir)
            build_exit_value = 21
            pass
        except Exception as e:
            oh.log_critical(f"Exception generated during build, aborting test launch: {e}.", exc_info=True)
            os.chdir(scripts_dir)
            build_exit_value = 1
            pass

        db.log_event(Event(run_id, EventName.BUILD,
                           EventState.COMPLETED if build_exit_value == 0 else EventState.FAILED))
    #-----------------------------------------------------
    # In this section we submit the job.                 -
    #                                                    -
    #-----------------------------------------------------
    job_id = "0"
    submit_exit_value = 0
    run_exit_value = 0
    if actions['submit'] and (build_exit_value != 0):
        message = f"No submit action due to prior failed build."
        oh.log_critical(message)
    elif actions['submit'] and (build_exit_value == 0):
        # determine run count and max
        run_count = 1
        max_count = 1
        max_subs_cfg = mymachine.test_config.get_max_submissions()
        if not max_subs_cfg:
            # Ensure we have a valid string so the template variable can resolve
            mymachine.test_config.set_max_submissions("-1")
        else:
            # If test.ini specified a finite amount of submissions (max_submissions):
            #   on 1st iteration, use the value from test.ini file
            #   on further iterations, get the resubmit count from `test_harness_driver.py -r N` invocation, passed through actions['resubmit']
            max_subs_count = int(max_subs_cfg)

            resub_count = actions['resubmit']
            if resub_count == -1: # 1st iteration
                resub_count = max_subs_count

            # decrement the value to set the resubmission count for the next test_harness_driver run
            resub_count -= 1

            run_count = max_subs_count - resub_count
            max_count = max_subs_count

            # update test config parameter for substitution in batch script we're about to create
            mymachine.test_config.set_max_submissions(str(resub_count))

        run_count_str = f'{run_count}/{max_count}'


        # Create the batch script
        make_batch_script_status = mymachine.make_batch_script()

        # Submit the batch script
        if make_batch_script_status:
            # Submit the batch script
            oh.log_info(f"Submitting, run count {run_count_str}.")
            db.log_event(Event(run_id, EventName.SUBMIT, EventState.STARTED))
            try:
                submit_exit_value = mymachine.submit_batch_script()
            except BaseException:
                db.log_event(Event(run_id, EventName.SUBMIT, EventState.FAILED))
                raise

            if submit_exit_value == 0:
                job_id = read_job_file(status_dir)
                if job_id == "0":
                    message = f"Submit error, failed to retrieve the job id."
                    oh.log_critical(message)
                    submit_exit_value = 1

            # The details of a successful submission holds the job id
            try:
                db.log_event(Event(run_id, EventName.SUBMIT,
                                   EventState.COMPLETED if submit_exit_value == 0 else EventState.FAILED,
                                   details={"job_id": job_id} if submit_exit_value == 0 else None))
            except ValueError as e:
                oh.log_error(f"The submission is not logged to the database: {e}")
        else:
            submit_exit_value = 1
    elif actions['run_local'] and (build_exit_value == 0):
        # then run the job locally
        make_batch_script_status = mymachine.make_batch_script()

        if make_batch_script_status:
            # run the batch script locally
            db.log_event(Event(run_id, EventName.EXECUTE, EventState.STARTED))
            kill_file = apptest.get_path_to_kill_file()
            if not Path(kill_file).exists():
                with open(kill_file,"w") as kf:
                    kf.write("")
                message =  "The kill file '{filename}' has been created.\n".format(filename=kill_file)
                oh.log_info(message)
            try:
                run_exit_value = mymachine.run_local_script()
            except BaseException:
                db.log_event(Event(run_id, EventName.EXECUTE, EventState.FAILED))
                raise
            db.log_event(Event(run_id, EventName.EXECUTE,
                               EventState.COMPLETED if run_exit_value == 0 else EventState.FAILED))

    #-----------------------------------------------------
    # In this section we check the the results.          -
    #                                                    -
    #-----------------------------------------------------
    check_exit_value = 0
    if actions['check']:
        if not actions['submit']:
            job_id = read_job_file(status_dir)
        if job_id != "0" or actions["run_local"]:
            db.log_event(Event(run_id, EventName.CHECK, EventState.STARTED))
            check_exit_value = mymachine.check_executable()
            mymachine.start_report_executable()
            mymachine.log_to_db()
            db.log_event(Event(run_id, EventName.CHECK,
                               EventState.COMPLETED if check_exit_value == 0 else EventState.FAILED))
        else:
            message = f"Check error, failed to retrieve the job id."
            oh.log_critical(message)
            check_exit_value = 1

    exit_values = {
        'build'     : build_exit_value,
        'check'     : check_exit_value,
        'submit'    : submit_exit_value,
        'run_local' : run_exit_value
    }
    return exit_values


def run_test(app,
             test,
             build=False,
             submit=False,
             check=False,
             resubmit=-1,
             unique_id=None,
             separate_build_stdio=False):
    """Builds, submits, and/or checks one instance of an application test.

    Besides going where all output goes, messages are written to the log
    file of the test instance, in its run archive.

    Parameters
    ----------
    app, test : str
        The names of the application and of the test.

    build, submit, check : bool
        The actions to perform. When none is selected, the test is built
        and submitted.

    resubmit : int
        How many more times the batch script may resubmit itself. -1 means
        no limit, and 0 stops the test cycle without doing anything.

    unique_id : str
        The unique id of an existing test instance. A new instance is
        started by default.

    separate_build_stdio : bool
        Write the stdout and stderr of the build to separate files.

    Returns
    -------
    int
        0 on success, otherwise the sum of the exit values of the actions.
    """
    # If none of the individual actions were specified, do 'build + submit'
    if not (build or submit or check):
        build = True
        submit = True

    if submit and resubmit == 0:
        # end of max_submissions
        oh.print('Resubmit count is 0. Stopping test cycle.\n')
        return 0

    # run_local is detected in run_actions later
    actions = {
        'build'    : build,
        'check'    : check,
        'submit'   : submit,
        'resubmit' : resubmit if submit else -1,
        'run_local': False
    }

    # Without a unique id this is a new run, which has to be logged to the database
    new_run = unique_id is None
    if unique_id is None:
        unique_id = rgt_utilities.unique_harness_id()
        oh.log_info(f'Generated unique id: {unique_id}')
    else:
        # The unique id is the run id in the database, so it must be a UUID
        try:
            unique_id = str(UUID(unique_id))
        except ValueError:
            raise ValueError(f"unique id {unique_id!r} is not a UUID") from None
        oh.log_info(f'Using unique id: {unique_id}')

    scripts_dir = os.path.join(get_config().path_to_tests, app, test, layout.test_scripts_dirname)

    # Building and submitting change the state of this process. Put it back
    # afterwards so that the caller and the next test are not affected.
    starting_dir = os.getcwd()
    starting_environ = dict(os.environ)
    starting_reuse_build_from = get_config().reuse_build_from
    # Besides the main log, this test instance has its own log file.
    with oh.log_to(get_path_to_logfile_from_scriptdir(scripts_dir, unique_id)):
        try:
            # The test is built, submitted, and checked from its Scripts directory
            os.chdir(scripts_dir)

            apptest = SubtestFactory.make_subtest(name_of_application=app,
                                                  name_of_subtest=test,
                                                  tag=unique_id)

            #
            # Check for the existence of the file "kill_test".
            # If the file exists then we return
            # without building and submitting scripts.
            #
            if submit:
                kill_file = apptest.get_path_to_kill_file()
                if Path(kill_file).exists():
                    message = f'The kill file {kill_file} exists. It must be removed to run this test.\n'
                    message += "Stopping test cycle."
                    oh.log_critical(message)
                    runarchive_dir = apptest.get_path_to_runarchive()
                    shutil.rmtree(runarchive_dir,ignore_errors=True)
                    return 0

            # Create the status and run archive directories for this test instance
            status_dir = apptest.create_test_status()
            ra_dir = apptest.create_test_runarchive()

            # Create the temporary workspace path for this test instance -- does not create build_dir
            workspace = get_config().path_to_sspace
            apptest.create_test_workspace(workspace)

            build_dir = apptest.get_path_to_workspace_build()
            if get_config().reuse_build_from and Path(get_config().reuse_build_from).exists():
                build_dir = get_config().reuse_build_from
            elif get_config().reuse_build_from:
                # otherwise, update this setting to the current build directory
                get_config().set_config_override("reuse_build_from", build_dir)
                # LEGACY: the submitted job reads this from the environment.
                os.environ['OTHCTL_REUSE_BUILD_FROM'] = build_dir

            # Update environment with the paths to test directories
            apptest_env_vars = {
                'APP_SOURCE_DIR'      : apptest.get_path_to_source(),
                'TEST_SCRIPTS_DIR'    : scripts_dir,
                'TEST_BUILD_DIR'      : build_dir,
                'TEST_WORK_DIR'       : apptest.get_path_to_workspace_run(),
                'TEST_SOURCE_DIR'     : apptest.get_path_to_test_source(),
                'TEST_STATUS_DIR'     : status_dir,
                'TEST_RUNARCHIVE_DIR' : ra_dir
            }
            rgt_utilities.set_harness_environment(apptest_env_vars, override=True)

            exit_values = run_actions(apptest,
                                      unique_id,
                                      actions,
                                      separate_build_stdio,
                                      new_run)

            exit_value = 0
            for action in ('build', 'run_local', 'submit', 'check'):
                if actions[action]:
                    oh.log_info(f'{action} exit value = {exit_values[action]}')
                    exit_value += exit_values[action]
            return exit_value
        finally:
            os.chdir(starting_dir)
            os.environ.clear()
            os.environ.update(starting_environ)
            get_config().set_config_override("reuse_build_from", starting_reuse_build_from)

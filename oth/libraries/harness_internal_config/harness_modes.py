#! /usr/bin/env python3

# These strings define the tasks that the tests can do.
checkout = "check_out_tests"
starttest = "start_tests"
stoptest = "stop_tests"

valid_modes = [checkout, starttest, stoptest]

def reorderTaskList(tasks):
    task_ordering = {
                      checkout: 1,
                      starttest: 2,
                      stoptest: 3
                    }
    result = sorted(tasks, key=lambda x: task_ordering[x])
    return result

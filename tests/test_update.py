from argparse import Namespace
from datetime import timedelta
from typing import Dict, List, Optional

import pytest

from oth.cli import update as update_module
from oth.db import Event, EventName, EventState, Run, get_db_hub, set_db_hub
from oth.schedulers import lsf, pbs, slurm
from oth.schedulers.base import BaseScheduler, JobState, JobStatus

FAILED = JobState.FAILED


@pytest.fixture(autouse=True)
def reset_hub():
    set_db_hub(None)
    yield
    set_db_hub(None)


@pytest.mark.parametrize(
    "output, state, detail",
    [
        ("RUNNING\n", JobState.RUNNING, "RUNNING"),
        ("PENDING\n", JobState.PENDING, "PENDING"),
        ("COMPLETING\n", JobState.RUNNING, "COMPLETING"),
        ("COMPLETED\n", JobState.COMPLETED, "COMPLETED"),
        ("TIMEOUT\n", FAILED, "TIMEOUT"),
        ("CANCELLED by 1234\n", FAILED, "CANCELLED"),
        ("NODE_FAIL\n", FAILED, "NODE_FAIL"),
        ("OUT_OF_MEMORY\n", FAILED, "OUT_OF_MEMORY"),
        ("SOMETHING_NEW\n", JobState.UNKNOWN, "SOMETHING_NEW"),
    ],
)
def test_slurm_job_state(output: str, state: JobState, detail: str) -> None:
    assert slurm.parse_job_state(output) == JobStatus(state, detail)


def test_slurm_job_state_without_a_line() -> None:
    assert slurm.parse_job_state("") is None
    assert slurm.parse_job_state("\n") is None


@pytest.mark.parametrize(
    "output, state",
    [
        ("PEND\n", JobState.PENDING),
        ("RUN\n", JobState.RUNNING),
        ("DONE\n", JobState.COMPLETED),
        ("EXIT\n", FAILED),
        ("ZOMBI\n", JobState.UNKNOWN),
    ],
)
def test_lsf_job_state(output: str, state: JobState) -> None:
    assert lsf.parse_job_state(output).state is state  # type: ignore[union-attr]


PBS_FINISHED = """Job Id: 123.server
    Job_Name = test
    job_state = F
    Exit_status = {}
"""


@pytest.mark.parametrize(
    "output, state",
    [
        ("    job_state = Q\n", JobState.PENDING),
        ("    job_state = R\n", JobState.RUNNING),
        (PBS_FINISHED.format(0), JobState.COMPLETED),
        (PBS_FINISHED.format(271), FAILED),
        ("    job_state = F\n", JobState.UNKNOWN),
    ],
)
def test_pbs_job_state(output: str, state: JobState) -> None:
    assert pbs.parse_job_state(output).state is state  # type: ignore[union-attr]


def test_pbs_job_state_without_a_state() -> None:
    assert pbs.parse_job_state("qstat: Unknown Job Id\n") is None


class StubScheduler(BaseScheduler):
    def __init__(self, states: Dict[str, JobStatus]):
        super().__init__()
        self.states = states
        self.asked: List[str] = []

    def submit_job(self, job) -> int:
        return 0

    def get_job_status(self, job_id: str) -> JobStatus:
        self.asked.append(job_id)
        return self.states.get(job_id, JobStatus(JobState.UNKNOWN))


def make_run(
    run_id: str,
    events: List[Event],
    scheduler: Optional[str] = "slurm",
) -> Run:
    run = Run(
        "app",
        "test",
        "/a",
        f"/a/test/Run_Archive/{run_id}",
        "/build",
        "user",
        "host",
        "machine",
        run_id=run_id,
        scheduler=scheduler,
    )
    db = get_db_hub()
    db.log_run(run)
    for event in events:
        db.log_event(event)
    return run


def submitted(run_id: str, job_id: str = "42") -> List[Event]:
    return [
        Event(run_id, EventName.BUILD, EventState.STARTED),
        Event(run_id, EventName.BUILD, EventState.COMPLETED),
        Event(run_id, EventName.SUBMIT, EventState.STARTED),
        Event(
            run_id, EventName.SUBMIT, EventState.COMPLETED, details={"job_id": job_id}
        ),
    ]


def run_update(monkeypatch, scheduler: StubScheduler) -> None:
    monkeypatch.setattr(update_module, "create_scheduler", lambda _type: scheduler)
    update_module.update(
        Namespace(
            start=timedelta(days=1), end=timedelta(0), application=None, test=None
        )
    )


RUN_A = "0197c0a2-7d3e-7000-8000-00000000000a"
RUN_B = "0197c0a2-7d3e-7000-8000-00000000000b"


def states_of(run_id: str) -> List[str]:
    return [f"{e.name.value} {e.state.value}" for e in get_db_hub().get_events(run_id)]


def test_failed_job_is_recorded(make_config, monkeypatch, capsys) -> None:
    make_run(RUN_A, submitted(RUN_A, "42"))
    scheduler = StubScheduler({"42": JobStatus(FAILED, "TIMEOUT")})
    run_update(monkeypatch, scheduler)

    assert scheduler.asked == ["42"]
    event = get_db_hub().get_event(RUN_A, EventName.EXECUTE, EventState.FAILED)
    assert event is not None
    assert event.details == {"scheduler_state": "TIMEOUT"}
    assert "TIMEOUT" in capsys.readouterr().out


def test_updating_again_does_not_ask_or_record_twice(make_config, monkeypatch) -> None:
    make_run(RUN_A, submitted(RUN_A))
    scheduler = StubScheduler({"42": JobStatus(FAILED, "TIMEOUT")})
    run_update(monkeypatch, scheduler)
    run_update(monkeypatch, scheduler)

    assert scheduler.asked == ["42"]  # the second time the run was finished
    assert states_of(RUN_A).count("EXECUTE FAILED") == 1


@pytest.mark.parametrize(
    "state", [JobState.PENDING, JobState.RUNNING, JobState.COMPLETED, JobState.UNKNOWN]
)
def test_other_states_record_nothing(make_config, monkeypatch, state) -> None:
    make_run(RUN_A, submitted(RUN_A))
    run_update(monkeypatch, StubScheduler({"42": JobStatus(state)}))
    assert states_of(RUN_A)[-1] == "SUBMIT COMPLETED"


def test_finished_and_local_runs_are_not_asked(make_config, monkeypatch) -> None:
    done = submitted(RUN_A) + [Event(RUN_A, EventName.CHECK, EventState.COMPLETED)]
    make_run(RUN_A, done)
    # a local run has no scheduler and no job id
    make_run(RUN_B, [Event(RUN_B, EventName.BUILD, EventState.COMPLETED)], None)
    scheduler = StubScheduler({"42": JobStatus(FAILED, "TIMEOUT")})
    run_update(monkeypatch, scheduler)

    assert scheduler.asked == []
    assert "EXECUTE FAILED" not in states_of(RUN_A) + states_of(RUN_B)


def test_unsupported_scheduler_is_skipped(make_config, capsys) -> None:
    make_run(RUN_A, submitted(RUN_A), scheduler="nonsense")
    update_module.update(
        Namespace(
            start=timedelta(days=1), end=timedelta(0), application=None, test=None
        )
    )
    assert "EXECUTE FAILED" not in states_of(RUN_A)
    assert "Checked 0 unfinished runs" in capsys.readouterr().out

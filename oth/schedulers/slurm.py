import subprocess
from typing import List

from oth.config import get_config
from oth.libraries.output_hub import oh

from .base import BaseScheduler, SchedulerJob


class Slurm(BaseScheduler):
    """Slurm scheduler class."""

    name: str = "Slurm"
    submit_executable: str = "sbatch"

    def submit_job(self, job: SchedulerJob) -> int:

        oh.log_info(
            f"Submitting job from Slurm class using batchfilename {job.batch_script}"
        )

        self._setup_job_env()

        submit_cmd: List[str] = [self.submit_executable]

        if get_config().submit_queue:
            submit_cmd.extend(["-p", str(get_config().submit_queue)])
        elif get_config().batch_queue:
            submit_cmd.extend(["-p", str(get_config().batch_queue)])

        if get_config().submit_args:
            submit_cmd.extend(str(get_config().submit_args).split())

        if get_config().submit_acct:
            submit_cmd.extend(["-A", str(get_config().submit_acct)])
        elif get_config().project_id:
            submit_cmd.extend(["-A", str(get_config().project_id)])

        submit_cmd.append(job.batch_script)

        oh.log_info(" ".join(submit_cmd))

        with open(self.submit_stdout_file, "w") as stdout, open(
            self.submit_stderr_file, "w"
        ) as stderr:
            result = subprocess.run(
                submit_cmd, stdout=stdout, stderr=stderr, check=False
            )

        with open(self.submit_stdout_file) as submit_stdout:
            records = submit_stdout.readlines()

        if result.returncode == 0:
            job_id_search = self.job_id_regex.search(records[0])
            if job_id_search:
                job.id = job_id_search.group(0)
                oh.print(f"SLURM JobID = {job.id}")
        else:
            with open(self.submit_stderr_file) as submit_stderr:
                oh.log_critical(submit_stderr.read())

        return result.returncode

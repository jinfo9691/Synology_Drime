"""Background scheduler for recurring jobs."""

import threading
import time

from . import db

TICK_SECONDS = 30


class Scheduler(object):
    """Fires jobs whose schedule is due.

    The scheduler is intentionally simple: every job carries an interval in
    minutes and a ``next_run_at`` timestamp. The tick wakes up, starts the
    due jobs through the runner and moves their next timestamp forward.
    """

    def __init__(self, runner):
        self.runner = runner
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread:
            return
        self._thread = threading.Thread(target=self._loop, name="drimesync-scheduler",
                                        daemon=True)
        self._thread.start()
        self.recompute_next_runs()
        self.run_startup_jobs()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                pass
            self._stop.wait(TICK_SECONDS)

    def tick(self, now=None):
        """Start every job that is due. Returns the ids that were started."""
        now = time.time() if now is None else now
        started = []
        for job in db.jobs_due(now):
            job_id = job["id"]
            try:
                self.runner.start(job_id, trigger="schedule")
                started.append(job_id)
            except RuntimeError:
                # Already running - simply try again later.
                pass
            interval = max(5, int(job.get("schedule_interval_min") or 360)) * 60
            db.set_next_run(job_id, now + interval)
        return started

    def recompute_next_runs(self):
        """Make sure every enabled job has a next timestamp."""
        now = time.time()
        for job in db.list_jobs():
            if not job.get("enabled") or not job.get("schedule_enabled"):
                if job.get("next_run_at"):
                    db.set_next_run(job["id"], None)
                continue
            if not job.get("next_run_at"):
                interval = max(5, int(job.get("schedule_interval_min") or 360)) * 60
                db.set_next_run(job["id"], now + interval)

    def run_startup_jobs(self):
        """Run the jobs that asked to be executed when the package starts."""
        for job in db.list_jobs():
            if job.get("enabled") and job.get("run_on_start"):
                try:
                    self.runner.start(job["id"], trigger="startup")
                except RuntimeError:
                    pass

"""Background polling of the session directories (apscheduler, in-process)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

log = logging.getLogger("pi_stats.scheduler")


class SyncScheduler:
    """Wraps apscheduler when installed, degrades to a plain thread otherwise."""

    def __init__(self, job: Callable[[], object], interval_seconds: float):
        self.job = job
        self.interval = max(float(interval_seconds), 5.0)
        self._scheduler = None
        self._thread = None

    def start(self) -> str:
        try:
            from apscheduler.schedulers.background import BackgroundScheduler
            from apscheduler.triggers.interval import IntervalTrigger

            self._scheduler = BackgroundScheduler(daemon=True)
            self._scheduler.add_job(
                self._run, IntervalTrigger(seconds=self.interval),
                id="pi-stats-sync", max_instances=1, coalesce=True,
            )
            self._scheduler.start()
            return "apscheduler"
        except ImportError:
            import threading

            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()
            return "thread"

    def _loop(self) -> None:  # pragma: no cover - fallback path
        import time

        while True:
            time.sleep(self.interval)
            self._run()

    def _run(self) -> None:
        try:
            self.job()
        except Exception:  # pragma: no cover - never kill the scheduler
            log.exception("background sync failed")

    def shutdown(self) -> None:
        if self._scheduler is not None:
            try:
                self._scheduler.shutdown(wait=False)
            except Exception:  # pragma: no cover
                pass


def make_sync_job(conn, roots: list[Path], *, default_context_limit: int = 128_000):
    from .sync import sync

    def job() -> dict:
        stats = sync(
            conn, roots, default_context_limit=default_context_limit, log=lambda *_a: None
        )
        return stats.as_dict()

    return job

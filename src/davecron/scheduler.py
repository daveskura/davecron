"""The scheduler that runs functions and commands on time."""

from __future__ import annotations

import logging
import threading
import time
import traceback
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta, timezone, tzinfo
from subprocess import Popen
from typing import IO, Any, TypeVar

from . import process
from .crontab import CrontabEntry
from .expression import CronExpression
from .localtime import LOCAL
from .runlog import RunLog, maintain_if_due

logger = logging.getLogger("davecron")
output_logger = logging.getLogger("davecron.output")

F = TypeVar("F", bound=Callable[[], Any])

# A job this late (the computer was asleep, say) is skipped, as cron does.
_LATE = timedelta(seconds=60)
# Longer lines are split, so that output without line ends can't fill the memory.
_MAX_LINE = 8000
# How often to look whether the monthly log cleanup is due, in seconds.
_MAINTENANCE = 600.0
# A clock set back further than this is a correction, not daylight saving.
_BIG_STEP = timedelta(hours=3)
# Windows only notices Ctrl+C between waits; elsewhere this just catches
# changes to the system clock and the crontab.
_MAX_WAIT = 1.0 if process.WINDOWS else 5.0


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _copy(name: str, pipe: IO[str], stream: str, log: RunLog | None) -> None:
    mark = "|" if stream == "out" else "!"
    while line := pipe.readline(_MAX_LINE):
        output_logger.info("%s: %s %s", name, mark, line.rstrip())
        if log:
            log.write(stream, line)


class Job:
    """A scheduled function or shell command."""

    def __init__(
        self,
        schedule: CronExpression | None,
        action: Callable[[], Any] | str,
        *,
        name: str | None = None,
        overlap: bool = True,
        env: Mapping[str, str] | None = None,
        timezone: tzinfo | None = None,
        logs: bool = True,
    ) -> None:
        self.schedule = schedule
        self.action = action
        self.name = name or (
            action if isinstance(action, str) else getattr(action, "__name__", repr(action))
        )
        self.overlap = overlap
        self.env = dict(env or {})
        self.timezone = timezone or LOCAL
        self.next_run: datetime | None = None
        self._lock = threading.Lock()
        self._threads: set[threading.Thread] = set()
        self._processes: set[Popen[str]] = set()
        self._killed: set[Popen[str]] = set()
        self._logs = logs

    def __repr__(self) -> str:
        return f"<Job {self.name!r} {self._schedule_text}>"

    @property
    def _schedule_text(self) -> str:
        return "@reboot" if self.schedule is None else str(self.schedule)

    def _plan(self, now: datetime) -> None:
        if self.schedule is not None:
            self.next_run = self.schedule.next_after(now.astimezone(self.timezone))

    @property
    def running(self) -> bool:
        with self._lock:
            return bool(self._threads)

    def _launch(self) -> None:
        with self._lock:
            if self._threads and not self.overlap:
                logger.warning("%s: skipped, the previous run is still going", self.name)
                return
            thread = threading.Thread(target=self._run, name=f"cron-{self.name}", daemon=True)
            self._threads.add(thread)
            thread.start()

    def _run(self) -> None:
        started = time.monotonic()
        command = self.action if isinstance(self.action, str) else None
        log = RunLog(self.name, command, self._schedule_text) if self._logs else None
        # Runs can overlap and print the same, so every message says which it is.
        name = f"{self.name} [run {log.id}]" if log and log.id else self.name
        logger.info("%s: started", name)
        status, code = "failed", None
        try:
            if command is not None:
                code, killed = self._run_command(name, command, log)
                status = "ok" if not code else "stopped" if killed else "failed"
                if code:
                    logger.error("%s: exited with code %s", name, code)
                    return
            elif callable(self.action):
                self.action()
                status = "ok"
            logger.info("%s: finished in %.1fs", name, time.monotonic() - started)
        except Exception:
            logger.exception("%s: failed", name)
            if log:
                for line in traceback.format_exc().splitlines():
                    log.write("err", line)
        finally:
            if log:
                log.finish(status, code)
            with self._lock:
                self._threads.discard(threading.current_thread())

    def _run_command(
        self, name: str, command: str, log: RunLog | None
    ) -> tuple[int, bool]:
        """Run a command; return its exit code and whether it was stopped."""
        with process.start(command, self.env) as running:
            with self._lock:
                self._processes.add(running)
            try:
                assert running.stdout is not None and running.stderr is not None
                # Read both at once: a command blocks when either pipe is full.
                errors = threading.Thread(
                    target=_copy, args=(name, running.stderr, "err", log), daemon=True
                )
                errors.start()
                _copy(name, running.stdout, "out", log)
                errors.join()
                code = running.wait()
                return code, running in self._killed
            finally:
                with self._lock:
                    self._processes.discard(running)
                    self._killed.discard(running)

    def _join(self, deadline: float) -> None:
        with self._lock:
            threads = list(self._threads)
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))

    def _kill(self) -> None:
        with self._lock:
            processes = list(self._processes)
            self._killed.update(processes)
        for running in processes:
            logger.warning("%s: still running at shutdown, stopping it", self.name)
            process.kill_tree(running)


class Cron:
    """Runs jobs on cron schedules.

    >>> cron = Cron()
    >>> @cron.job("*/5 * * * *")
    ... def sync(): ...
    >>> cron.run()  # doctest: +SKIP

    Runs and their output are recorded for ``davecron logs`` and ``davecron
    viewer``, unless ``logs`` is False.
    """

    def __init__(self, timezone: tzinfo | None = None, *, logs: bool = True) -> None:
        self.timezone = timezone
        self._logs = logs
        self._jobs: list[Job] = []
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._active = False
        self._thread: threading.Thread | None = None
        self._last_tick: datetime | None = None
        self._retired: list[Job] = []
        self._on_tick: Callable[[], None] | None = None

    @property
    def jobs(self) -> list[Job]:
        with self._lock:
            return list(self._jobs)

    def add(
        self,
        schedule: str | CronExpression,
        action: Callable[[], Any] | str,
        *,
        name: str | None = None,
        overlap: bool = True,
        env: Mapping[str, str] | None = None,
        timezone: tzinfo | None = None,
    ) -> Job:
        """Schedule a function, or a shell command given as a string.

        ``@reboot`` runs once, when the scheduler starts. With
        ``overlap=False`` a run is skipped while the previous one is going.
        """
        parsed: CronExpression | None
        if isinstance(schedule, CronExpression):
            parsed = schedule
        elif schedule.strip().lower() == "@reboot":
            parsed = None
        else:
            parsed = CronExpression(schedule)
        job = Job(parsed, action, name=name, overlap=overlap, env=env,
                  timezone=timezone or self.timezone, logs=self._logs)
        with self._lock:
            job._plan(_utc_now())
            self._jobs.append(job)
            if self._active and parsed is None:
                job._launch()
        self._wake.set()
        return job

    def job(self, schedule: str, **options: Any) -> Callable[[F], F]:
        """Decorator form of :meth:`add`."""

        def register(function: F) -> F:
            self.add(schedule, function, **options)
            return function

        return register

    def remove(self, job: Job) -> None:
        """Unschedule a job. A run in progress is left to finish."""
        with self._lock:
            self._jobs.remove(job)
            self._retired.append(job)

    def set_entries(self, entries: Iterable[CrontabEntry]) -> None:
        """Replace all jobs with crontab entries, without re-running @reboot."""
        now = _utc_now()
        jobs = [
            Job(e.schedule, e.command, env=e.env, timezone=e.timezone or self.timezone,
                logs=self._logs)
            for e in entries
        ]
        with self._lock:
            for job in jobs:
                job._plan(now)
            self._retired += self._jobs
            self._jobs = jobs
        self._wake.set()

    def _tick(self, now: datetime) -> None:
        """Launch everything due at ``now`` and plan the following runs."""
        with self._lock:
            back = self._last_tick - now if self._last_tick else timedelta(0)
            self._last_tick = now
            for job in self._jobs:
                if job.schedule is None or job.next_run is None:
                    continue
                if back > _BIG_STEP or (back > _LATE and job.schedule.is_interval):
                    logger.warning("%s: the clock went back, planning again", job.name)
                    job._plan(now)
                elif job.next_run <= now:
                    if now - job.next_run <= _LATE:
                        job._launch()
                    else:
                        logger.warning("%s: missed its run at %s", job.name, job.next_run)
                    job._plan(now)
            self._retired = [job for job in self._retired if job.running]

    def _delay(self, now: datetime) -> float:
        with self._lock:
            waits = [(job.next_run - now).total_seconds() for job in self._jobs if job.next_run]
        return max(0.0, min([_MAX_WAIT, *waits]))

    def _begin(self) -> None:
        with self._lock:
            if self._active:
                raise RuntimeError("this scheduler is already running")
            self._active = True
            self._stopping.clear()
            self._last_tick = None
            now = _utc_now()
            for job in self._jobs:
                if job.schedule is None:
                    job._launch()
                else:
                    job._plan(now)

    def _loop(self) -> None:
        maintained: float | None = None
        try:
            while not self._stopping.is_set():
                if self._logs and (
                    maintained is None or time.monotonic() - maintained > _MAINTENANCE
                ):
                    maintained = time.monotonic()
                    threading.Thread(
                        target=maintain_if_due, name="cron-maintenance", daemon=True
                    ).start()
                self._wake.clear()
                self._tick(_utc_now())
                if self._on_tick:
                    self._on_tick()
                if self._stopping.is_set():
                    break
                self._wake.wait(self._delay(_utc_now()))
        finally:
            self._active = False

    def run(self) -> None:
        """Run jobs until :meth:`stop` is called or Ctrl+C is pressed."""
        self._begin()
        try:
            self._loop()
        except KeyboardInterrupt:
            logger.info("interrupted")

    def start(self) -> None:
        """Run jobs from a background thread and return immediately."""
        self._begin()
        self._thread = threading.Thread(target=self._loop, name="cron", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop scheduling. Safe to call from a job or a signal handler."""
        self._stopping.set()
        self._wake.set()

    def wait(self, timeout: float = 10.0) -> None:
        """After stopping, give running jobs ``timeout`` seconds to finish.

        Commands still going after that are stopped. Python functions cannot
        be, and end with the process.
        """
        deadline = time.monotonic() + timeout
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout)
        with self._lock:
            jobs = self._jobs + self._retired
        for job in jobs:
            job._join(deadline)
        for job in jobs:
            job._kill()
        for job in jobs:
            job._join(time.monotonic() + 2.0)

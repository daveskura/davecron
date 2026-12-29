import logging
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from davecron import Cron, CronError, process
from davecron.localtime import LOCAL

PYTHON = f'"{sys.executable}"'


def until(condition, timeout=15):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


def test_runs_on_the_minute_in_real_time(monkeypatch):
    # Shift the clock so that a minute starts one second from now.
    real = datetime.now(timezone.utc)
    shift = real.replace(second=59, microsecond=0) - real
    monkeypatch.setattr("davecron.scheduler._utc_now", lambda: datetime.now(timezone.utc) + shift)
    cron, fired = Cron(), threading.Event()
    cron.job("* * * * *")(fired.set)
    cron.start()
    assert not fired.wait(0.5)
    assert fired.wait(3)
    cron.stop()
    cron.wait()


def tick_setup(schedule="0 * * * *", **options):
    calls = []
    cron = Cron(timezone.utc)
    job = cron.add(schedule, lambda: calls.append(1), **options)
    start = datetime(2026, 1, 1, 0, 30, tzinfo=timezone.utc)
    job._plan(start)
    cron._tick(start)
    return cron, job, calls, start


def test_fires_once_per_match():
    cron, job, calls, start = tick_setup()
    for minutes in (29, 30, 30.5, 31, 90):
        cron._tick(start + timedelta(minutes=minutes))
    until(lambda: not job.running)
    assert len(calls) == 2


def test_missed_while_asleep_is_skipped(caplog):
    cron, job, calls, start = tick_setup()
    cron._tick(start + timedelta(hours=5))
    assert "missed" in caplog.text and not calls
    assert job.next_run == datetime(2026, 1, 1, 6, tzinfo=timezone.utc)


@pytest.mark.parametrize("schedule,back,replanned", [
    ("0 * * * *", timedelta(hours=1), True),
    ("0 1 * * *", timedelta(hours=1), False),
    ("0 1 * * *", timedelta(days=2), True),
])
def test_clock_set_back(schedule, back, replanned):
    cron, job, _, start = tick_setup(schedule)
    before = job.next_run
    cron._tick(start - back)
    assert (job.next_run != before) == replanned


def test_overlap():
    for overlap, expected in ((True, 2), (False, 1)):
        gate, calls = threading.Event(), []
        cron = Cron()
        job = cron.add("@daily", lambda c=calls, g=gate: (c.append(1), g.wait(10)), overlap=overlap)
        job._launch()
        job._launch()
        until(lambda c=calls, n=expected: len(c) == n)
        gate.set()
        until(lambda j=job: not j.running)
        assert len(calls) == expected


def test_reboot_and_failing_job(caplog):
    def broken():
        raise ValueError("boom")

    cron = Cron()
    job = cron.add("@reboot", broken)
    cron.start()
    until(lambda: "boom" in caplog.text and not job.running)
    with pytest.raises(RuntimeError):
        cron.start()
    cron.stop()
    cron.wait()
    cron.start()  # can be started again
    cron.stop()
    cron.wait()


def test_command_output_env_and_exit_code(caplog):
    caplog.set_level(logging.INFO)
    code = "import os,sys; print(os.environ['GREETING']); print('oh', file=sys.stderr); sys.exit(3)"
    job = Cron().add("@daily", f'{PYTHON} -c "{code}"', name="cmd", env={"GREETING": "hi there"})
    job._launch()
    until(lambda: not job.running)
    assert "cmd [run 1]: | hi there" in caplog.messages
    assert "cmd [run 1]: ! oh" in caplog.messages
    assert "cmd [run 1]: exited with code 3" in caplog.messages


def test_wait_stops_long_commands():
    cron = Cron()
    # The second command keeps the shell alive, so the sleeper is a grandchild.
    job = cron.add("@reboot", f'{PYTHON} -c "import time; time.sleep(60)" && echo done')
    cron.start()
    until(lambda: job._processes)
    cron.stop()
    began = time.monotonic()
    cron.wait(0.2)
    assert time.monotonic() - began < 10
    assert not job.running


def test_bad_schedule():
    with pytest.raises(CronError):
        Cron().add("nope", print)


@pytest.mark.skipif(process.WINDOWS, reason="POSIX shell")
def test_posix_shell():
    assert process.shell_arguments("date +\\%Y", None)["args"] == ["/bin/sh", "-c", "date +%Y"]


def test_windows_shell_choice(monkeypatch):
    monkeypatch.setattr(process, "WINDOWS", True)
    monkeypatch.setattr("shutil.which", lambda s: None if s.startswith("/") else f"C/{s}.exe")
    command = r"dir C:\Users\%USERNAME%"
    default = {"args": command, "shell": True}
    assert process.shell_arguments(command, None) == default
    assert process.shell_arguments(command, "/bin/bash") == default
    assert process.shell_arguments(command, "pwsh")["args"][-2:] == ["-Command", command]
    assert process.shell_arguments(command, "bash")["args"][1:] == ["-c", command]


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs time.tzset")
def test_local_timezone_follows_dst(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        first = datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc).astimezone(LOCAL)
        second = datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc).astimezone(LOCAL)
        assert (first.hour, first.fold, second.hour, second.fold) == (1, 0, 1, 1)
        assert second.astimezone(timezone.utc).hour == 6
        assert datetime(2026, 7, 1, tzinfo=LOCAL).utcoffset() == timedelta(hours=-4)
    finally:
        monkeypatch.undo()
        time.tzset()

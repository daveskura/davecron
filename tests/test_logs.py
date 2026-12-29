import subprocess
import sys
import threading
import time
from datetime import datetime
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

import pytest

from davecron import Cron, runlog
from davecron.cli import main
from davecron.process import WINDOWS
from davecron.runlog import (
    RunLog,
    cleanup_settings,
    find_lines,
    find_run,
    find_runs,
    logs_file,
    maintain,
    report,
)
from davecron.viewer import make_server

PYTHON = f'"{sys.executable}"'


def until(condition, timeout=30):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.05)


def run_job(action, **options):
    job = Cron().add("@daily", action, **options)
    job._launch()
    until(lambda: not job.running)
    return find_runs()[0]


def printed(run, stream=None):
    return [line.text for line in find_lines(run, stream=stream)]


def record(job="job", out="", err="", status="ok", schedule="@daily"):
    log = RunLog(job, None, schedule)
    for stream, text in (("out", out), ("err", err)):
        if text:
            log.write(stream, text)
    log.finish(status)
    return find_runs()[0]


def test_lines_are_saved_in_order_with_their_stream():
    code = "import sys; print('one'); print('two', file=sys.stderr); print('three'); sys.exit(3)"
    run = run_job(f'{PYTHON} -c "{code}"', name="demo")
    assert (run.job, run.status, run.exit_code) == ("demo", "failed", 3)
    assert printed(run, "out") == ["one", "three"] and printed(run, "err") == ["two"]
    assert (run.out_lines, run.err_lines) == (2, 1) and run.seconds > 0
    assert all(line.time >= run.started for line in find_lines(run))


def test_both_pipes_full_and_long_lines():
    code = "import sys; [print('x'*99, file=f) for f in (sys.stderr, sys.stdout) for _ in 'y'*5000]"
    run = run_job(f'{PYTHON} -c "{code}"')
    assert (run.status, run.out_lines, run.err_lines) == ("ok", 5000, 5000)
    assert len(printed(run)) == 10000
    run = run_job(f"{PYTHON} -c \"print('x' * 20000)\"")
    assert [len(text) for text in printed(run)] == [8000, 8000, 4000]


def test_many_writers():
    """Threads of one process and separate processes, all writing at once."""
    code = (
        "import threading; from davecron.runlog import RunLog\n"
        "def work(k):\n"
        "    log = RunLog(f'job{k}', None, '@daily')\n"
        "    for n in range(500): log.write('out', f'{k} {n}')\n"
        "    log.finish('ok')\n"
        "ts = [threading.Thread(target=work, args=(k,)) for k in range(10)]\n"
        "[t.start() for t in ts]; [t.join() for t in ts]"
    )
    processes = [subprocess.Popen([sys.executable, "-c", code], stderr=subprocess.PIPE)
                 for _ in range(4)]
    for process in processes:
        assert process.communicate(timeout=60)[1] == b"" and process.returncode == 0
    runs = find_runs()
    assert len(runs) == 40
    for run in runs:
        key = run.job.removeprefix("job")
        assert run.status == "ok" and printed(run) == [f"{key} {n}" for n in range(500)]


def test_new_file_opened_by_several_at_once(tmp_path):
    """Such as the viewer looking just as the first job ever starts."""
    barrier = threading.Barrier(4)
    errors = []

    def work():
        for number in range(300):
            barrier.wait()
            try:
                runlog._open(tmp_path / str(number) / "logs.db").close()
            except Exception as error:
                errors.append(error)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors


def test_function_runs():
    assert run_job(lambda: None, name="fine").status == "ok"

    def broken():
        raise ValueError("boom")

    run = run_job(broken)
    assert run.status == "failed" and printed(run)[-1] == "ValueError: boom"


def test_logs_can_be_off_or_unwritable(caplog):
    job = Cron(logs=False).add("@daily", "echo hi")
    job._launch()
    until(lambda: not job.running)
    assert not logs_file().exists()
    logs_file().mkdir(parents=True)
    job = Cron().add("@daily", "echo still-runs")
    caplog.set_level("INFO")
    job._launch()
    until(lambda: not job.running)
    assert "| still-runs" in caplog.text and "can't save job output" in caplog.text


@pytest.mark.skipif(WINDOWS, reason="Windows does not delete open files")
def test_deleted_logs_start_again():
    record("before")
    for path in logs_file().parent.glob("logs.db*"):
        path.unlink()
    record("after")
    assert [run.job for run in find_runs()] == ["after"]
    assert logs_file().stat().st_mode & 0o777 == 0o600


def test_stopped_at_shutdown():
    cron = Cron()
    job = cron.add("@reboot", f"{PYTHON} -c \"import time; print('hi'); time.sleep(60)\"")
    cron.start()
    until(lambda: find_runs() and printed(find_runs()[0]) == ["hi"])  # visible while running
    assert find_runs()[0].status == "running"
    cron.stop()
    cron.wait(0.1)
    until(lambda: not job.running)
    assert find_runs()[0].status == "stopped"


def test_interrupted_when_davecron_is_killed():
    code = (
        "import time; from davecron.runlog import RunLog;"
        "log = RunLog('victim', None, '@daily'); log.write('out', 'half'); time.sleep(60)"
    )
    process = subprocess.Popen([sys.executable, "-c", code])
    try:
        until(lambda: find_runs() and printed(find_runs()[0]) == ["half"])
        assert find_runs()[0].status == "running"
    finally:
        process.kill()
        process.wait()
    until(lambda: find_runs()[0].status == "interrupted")
    run = find_runs()[0]
    assert printed(run) == ["half"] and run.out_lines == 1


def test_endless_output_keeps_both_ends(monkeypatch, capsys):
    monkeypatch.setattr(runlog, "MAX_LINES", 300)
    monkeypatch.setattr(runlog, "_FIRST_LINES", 50)
    log = RunLog("big", None, "@daily")
    for number in range(1, 1001):
        log.write("out", f"line {number}")
    log.finish("ok")
    run = find_runs()[0]
    numbers = [line.number for line in find_lines(run)]
    assert numbers == [*range(1, 51), *range(751, 1001)] and run.out_lines == 1000
    main(["logs", str(run.id)])
    assert "... 700 lines left out ..." in capsys.readouterr().out


def test_overlapping_runs_with_the_same_output_stay_apart(viewer, tmp_path, caplog):
    """Two runs of one job, printing the same text at the same time."""
    caplog.set_level("INFO")
    script = tmp_path / "same.py"
    script.write_text(
        "import sys, time\n"
        "for n in range(5):\n"
        "    print('same'); print('same', file=sys.stderr); time.sleep(0.2)\n"
    )
    job = Cron().add("@daily", f'{PYTHON} "{script}"', name="twin")
    job._launch()
    job._launch()
    until(lambda: not job.running)
    second, first = find_runs()
    assert first.id != second.id
    assert second.started.timestamp() < first.started.timestamp() + first.seconds  # overlapped
    for run in (first, second):
        assert (run.job, run.schedule) == ("twin", "@daily")
        assert (run.out_lines, run.err_lines) == (5, 5)
        assert printed(run, "out") == printed(run, "err") == ["same"] * 5
        assert f"Run {run.id} of twin" in get(f"{viewer}run/{run.id}")
        assert caplog.messages.count(f"twin [run {run.id}]: | same") == 5


def test_run_numbers_are_never_reused():
    record("a")
    last = record("b")
    cleanup_settings(days=0.00001)
    time.sleep(1)
    assert maintain() == 2 and not find_runs()
    assert record("c").id == last.id + 1


def test_maintenance_applies_limits_and_shrinks_the_file(capsys):
    record("old")
    with runlog._reading() as db:
        db.execute("UPDATE runs SET started = started - 31 * 86400")
    for name in ("first", "second", "third"):
        log = RunLog(name, None, "@daily")
        for _ in range(300):
            log.write("out", "x" * 8000)
        log.finish("ok")
    running = RunLog("busy", None, "@daily")
    assert len(find_runs()) == 5
    assert main(["cleanup"]) == 0
    out = capsys.readouterr().out
    assert "Deleted 1 run" in out and "30 days, 500 MB" in out
    assert logs_file().stat().st_size > 7_000_000
    assert main(["cleanup", "--mb", "6"]) == 0
    assert [run.job for run in find_runs()] == ["busy", "third", "second"]
    assert logs_file().stat().st_size < 6_000_000
    assert main(["cleanup", "--mb", "0.01"]) == 0
    assert [run.job for run in find_runs()] == ["busy"]  # never one in progress
    assert logs_file().stat().st_size < 200_000
    running.finish("ok")
    assert main(["cleanup", "--days", "-1"]) == 1
    assert cleanup_settings(days=0, every="quarter") == (0, 0.01, "quarter")


def set_last_cleanup(*date):
    when = datetime(*date).timestamp()
    with runlog._reading() as db:
        runlog._save_settings(db, cleaned=when)


@pytest.mark.parametrize("every,last,now,due", [
    ("month", (2026, 1, 1), (2026, 1, 31, 23, 59), False),
    ("month", (2026, 1, 31), (2026, 2, 1), True),
    ("month", (2026, 12, 5), (2027, 1, 1), True),
    ("month", (2026, 1, 1), (2026, 6, 15), True),  # was off for months
    ("quarter", (2026, 1, 1), (2026, 3, 31, 23, 59), False),
    ("quarter", (2026, 3, 31), (2026, 4, 1), True),
    ("quarter", (2026, 12, 31), (2027, 1, 1), True),
])
def test_cleanup_is_due_monthly_or_quarterly(monkeypatch, every, last, now, due):
    cleanup_settings(every=every)
    set_last_cleanup(*last)
    monkeypatch.setattr("davecron.runlog.time.time", datetime(*now).timestamp)
    assert runlog._cleanup_due() == due


def test_scheduler_only_cleans_up_when_due(monkeypatch):
    monkeypatch.setattr("davecron.scheduler._MAINTENANCE", 0.1)
    monkeypatch.setattr("davecron.scheduler._MAX_WAIT", 0.1)
    record("old")
    with runlog._reading() as db:
        db.execute("UPDATE runs SET started = started - 31 * 86400")
    cron = Cron()
    cron.start()
    time.sleep(1)
    assert find_runs()  # new logs: the first cleanup is next month
    set_last_cleanup(2020, 1, 1)
    until(lambda: not find_runs())
    until(lambda: not runlog._cleanup_due())
    cron.stop()
    cron.wait()


def test_filters_and_report():
    record("a", "Timeout here")
    record("a", err="bad", status="failed")
    record("b")
    assert len(find_runs(text="timeout")) == 1
    assert not find_runs(text="time_ut") and not find_runs(text="%")
    assert len(find_runs(job="a", limit=1)) == 1
    assert [run.job for run in find_runs(status="failed")] == ["a"]
    record("b", schedule="@hourly")
    a, b, hourly = report(find_runs(days=1))
    assert (b.schedule, hourly.schedule, hourly.runs) == ("@daily", "@hourly", 1)
    assert len(find_runs(job="b", schedule="@hourly")) == 1
    assert (a.job, a.runs, a.ok, a.failed) == ("a", 2, 1, 1) and b.job == "b"


def test_logs_and_report_commands(capsys):
    assert main(["logs"]) == 0
    assert "No runs" in capsys.readouterr().out
    run = record("backup", "saved é", "careful")
    assert main(["logs"]) == 0
    assert "backup" in capsys.readouterr().out
    assert main(["logs", str(run.id)]) == 0
    out = capsys.readouterr().out
    assert "saved é" in out and "careful" in out
    assert main(["logs", "999"]) == 1
    assert main(["report"]) == 0
    assert "backup" in capsys.readouterr().out


@pytest.fixture
def viewer():
    server, address = make_server()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield address
    server.shutdown()
    server.server_close()


def get(address):
    with urlopen(address) as response:
        return response.read().decode()


def test_viewer(viewer):
    assert "No runs match" in get(viewer)
    run = record("<b>job</b>", "<script>alert(1)</script>", "warned")
    record("other", "quiet")
    page = get(viewer)
    assert "&lt;b&gt;job" in page and "<b>job" not in page and "Report by job" in page
    page = get(f"{viewer}run/{run.id}")
    assert "&lt;script&gt;alert" in page and "<script>" not in page and "warned" in page
    assert get(f"{viewer}run/{run.id}/text?stream=out") == "<script>alert(1)</script>\n"
    assert get(f"{viewer}run/{run.id}/text").endswith("warned\n")
    assert "warned" not in get(f"{viewer}run/{run.id}?stream=out")
    found = get(f"{viewer}?{urlencode({'text': 'quiet', 'days': 'junk', 'before': 'x'})}")
    assert f"run/{run.id + 1}" in found.split("<h2>Runs")[1]
    assert f"run/{run.id}\"" not in found.split("<h2>Runs")[1]
    assert find_run(run.id) == run


@pytest.mark.parametrize("path", ["", "run/1", "x/run/1"])
def test_viewer_needs_its_key(viewer, path):
    record(out="private")
    with pytest.raises(HTTPError, match="404"):
        get(viewer.rsplit("/", 2)[0] + "/" + path)


def test_viewer_unknown_run(viewer):
    for path in ("run/999", "run/../logs.db", "nope"):
        with pytest.raises(HTTPError, match="404"):
            get(viewer + path)

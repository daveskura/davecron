import os
import signal
import subprocess
import sys
import time

import pytest

from davecron.cli import main
from davecron.process import WINDOWS


@pytest.fixture(autouse=True)
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path / "davecron" / "crontab"


def test_add_list_check(config, capsys):
    assert main(["add", "@daily", "echo é"]) == 0
    assert main(["add", "*/5 * * * *", "echo two"]) == 0
    assert main(["check"]) == 0
    assert "2 job(s)" in capsys.readouterr().out
    assert main(["list"]) == 0
    out = capsys.readouterr().out
    assert "*/5 * * * *  echo two" in out and out.count("next:") == 2


def test_add_rejects_bad_job(config, capsys):
    assert main(["add", "61 * * * *", "x"]) == 1
    assert main(["add", "@daily", "x\n@daily y"]) == 1
    assert main(["add", "#", "x"]) == 1
    assert not config.exists()


def test_next(capsys):
    assert main(["next", "0 0 1 1 *", "-n", "3"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 3


def test_missing_file(capsys):
    assert main(["list"]) == 1
    assert "not found" in capsys.readouterr().err


def wait_for(path, text):
    end = time.monotonic() + 40
    while text not in (path.read_text("utf-8") if path.exists() else ""):
        assert time.monotonic() < end, path.read_text("utf-8")
        time.sleep(0.1)


def test_run_locks_reloads_and_stops(config, tmp_path, capfd):
    main(["add", "@reboot", "echo started-up"])
    log = tmp_path / "log.txt"
    process = subprocess.Popen(
        [sys.executable, "-m", "davecron", "run", "--log-file", str(log)], env=os.environ
    )
    try:
        wait_for(log, "echo started-up [run 1]: finished")
        assert "| started-up" not in log.read_text("utf-8")
        assert main(["logs", "1"]) == 0
        assert "| started-up" in capfd.readouterr().out
        assert main(["run"]) == 1
        assert "already being run" in capfd.readouterr().err
        config.write_text("not a crontab", "utf-8")
        wait_for(log, "keeping the previous jobs")
        config.write_text("@daily echo changed\n", "utf-8")
        wait_for(log, "reloaded")
        if not WINDOWS:
            process.send_signal(signal.SIGTERM)
            assert process.wait(15) == 0
            assert "stopping" in log.read_text("utf-8")
    finally:
        process.kill()
        process.wait()

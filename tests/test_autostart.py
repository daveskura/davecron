import os
import subprocess
import sys
import time

import pytest

from davecron import CronError, autostart
from davecron.cli import main
from davecron.files import default_crontab, is_running
from davecron.process import WINDOWS

linux_only = pytest.mark.skipif(WINDOWS, reason="systemd")


@pytest.fixture(autouse=True)
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path


def test_stop(config, capsys):
    assert main(["stop"]) == 0
    assert "not running" in capsys.readouterr().out
    main(["add", "@daily", "echo hi"])
    process = subprocess.Popen([sys.executable, "-m", "davecron", "run"], env=os.environ)
    try:
        end = time.monotonic() + 15
        while not is_running(default_crontab()):
            assert time.monotonic() < end
            time.sleep(0.1)
        time.sleep(1)  # past the point where a leftover stop file is cleared
        assert main(["stop"]) == 0
        assert process.wait(5) == 0
    finally:
        process.kill()
        process.wait()


@linux_only
def test_unit_quoting(monkeypatch):
    monkeypatch.setattr(sys, "executable", '/a b/$x/100%/"py')
    monkeypatch.setenv("XDG_CONFIG_HOME", "/c d/$y")
    text = autostart.unit_text()
    assert 'ExecStart="/a b/$$x/100%%/\\"py" -m davecron run\n' in text
    assert 'Environment="XDG_CONFIG_HOME=/c d/$y"\n' in text


@linux_only
def test_without_systemd(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(CronError, match="systemd"):
        autostart.register()
    assert not autostart._unit_path().exists()


@pytest.mark.skipif(
    not os.environ.get("DAVECRON_TEST_INSTALL"),
    reason="changes this computer's startup settings; set DAVECRON_TEST_INSTALL=1 to run",
)
def test_install_for_real(config, capsys):
    ran = config / "ran.txt"
    main(["add", "@reboot", f'echo ran> "{ran}"'])
    try:
        assert main(["install"]) == 0, capsys.readouterr()
        end = time.monotonic() + 15
        while not ran.exists():
            assert time.monotonic() < end
            time.sleep(0.1)
        assert main(["install"]) == 0
        assert "already running" in capsys.readouterr().out
        if WINDOWS:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, autostart._RUN_KEY) as key:
                command, _ = winreg.QueryValueEx(key, "davecron")
            assert "pythonw.exe" in command
            # What Windows does at login: run the stored text as it is.
            assert main(["stop"]) == 0
            ran.unlink()
            subprocess.Popen(command)
            end = time.monotonic() + 15
            while not ran.exists():
                assert time.monotonic() < end
                time.sleep(0.1)
        else:
            state = subprocess.run(
                ["systemctl", "--user", "is-enabled", "davecron"], capture_output=True, text=True
            )
            assert state.stdout.strip() == "enabled"
    finally:
        assert main(["uninstall"]) == 0
    assert not is_running(default_crontab())
    assert main(["uninstall"]) == 0
    assert "was not set to start" in capsys.readouterr().out

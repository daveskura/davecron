"""Starting davecron at login: a systemd user service, or a Windows Run entry."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from .expression import CronError
from .files import APP, config_dir

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def log_file() -> Path:
    """Where the background process logs on Windows. Linux uses the journal."""
    return config_dir() / f"{APP}.log"


def windows_command() -> list[str]:
    # pythonw is Python without a console window.
    python = Path(sys.executable).with_name("pythonw.exe")
    if not python.exists():
        raise CronError(f"{python} not found, so {APP} can't run without a window")
    return [str(python), "-m", APP, "run", "--log-file", str(log_file())]


def _unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / f"{APP}.service"


def _unit_quote(text: str, *, command: bool = False) -> str:
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{text.replace("$", "$$") if command else text}"'


def unit_text() -> str:
    lines = [
        "[Unit]",
        f"Description={APP}",
        "",
        "[Service]",
        f"ExecStart={_unit_quote(sys.executable, command=True)} -m {APP} run",
        "Restart=on-failure",
        "RestartSec=10",
        # Leaves room for the 10 seconds that running jobs get to finish.
        "TimeoutStopSec=30",
        "KillMode=mixed",
    ]
    if config := os.environ.get("XDG_CONFIG_HOME"):
        lines.append(f"Environment={_unit_quote(f'XDG_CONFIG_HOME={config}')}")
    return "\n".join([*lines, "", "[Install]", "WantedBy=default.target", ""])


def _systemctl(*args: str) -> None:
    try:
        result = subprocess.run(
            ["systemctl", "--user", *args], capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        raise CronError(f"this needs systemd; start '{APP} run' another way here") from None
    if result.returncode:
        raise CronError(f"systemctl --user {' '.join(args)} failed: {result.stderr.strip()}")


def register() -> None:
    """Start davecron at every login from now on."""
    if sys.platform == "win32":
        import winreg

        if "WindowsApps" in Path(sys.base_prefix).parts:
            raise CronError(
                "Python from the Microsoft Store can't change startup settings; "
                "use Python from python.org"
            )
        command = subprocess.list2cmdline(windows_command())
        if len(command) > 260:
            raise CronError(f"Windows allows 260 characters for a startup command: {command}")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            winreg.SetValueEx(key, APP, 0, winreg.REG_SZ, command)
    else:
        _systemctl("--version")
        path = _unit_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(unit_text(), encoding="utf-8")
        _systemctl("daemon-reload")
        _systemctl("enable", path.name)


def unregister() -> bool:
    """Undo :func:`register`. Returns False if there was nothing to undo."""
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, APP)
        except FileNotFoundError:
            return False
    else:
        path = _unit_path()
        if not path.exists():
            return False
        _systemctl("disable", path.name)
        path.unlink()
        _systemctl("daemon-reload")
    return True


def start_now() -> None:
    """Start the background process that :func:`register` set up."""
    if sys.platform == "win32":
        subprocess.Popen(
            windows_command(),
            cwd=Path.home(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    else:
        _systemctl("restart", _unit_path().name)

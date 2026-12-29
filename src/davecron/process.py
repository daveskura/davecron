"""Running shell commands. All platform differences for commands live here."""

from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

WINDOWS = sys.platform == "win32"

logger = logging.getLogger("davecron")


def shell_arguments(command: str, shell: str | None) -> dict[str, Any]:
    """Popen arguments that run ``command`` in the right shell."""
    if not WINDOWS:
        # Standard cron needs "%" escaped as "\%"; accept that spelling.
        return {"args": [shell or "/bin/sh", "-c", command.replace("\\%", "%")]}
    found = shutil.which(shell) if shell else None
    if shell and not found:
        logger.warning("SHELL %s was not found; using cmd.exe", shell)
    name = Path(found).stem.lower() if found else "cmd"
    if found and name in ("powershell", "pwsh"):
        return {"args": [found, "-NoProfile", "-NonInteractive", "-Command", command]}
    if found and name != "cmd":
        return {"args": [found, "-c", command]}
    return {"args": command, "shell": True}


def start(command: str, env: Mapping[str, str]) -> subprocess.Popen[str]:
    """Start ``command`` in the home directory with a pipe for each output."""
    # Python programs otherwise hold back what they print to a pipe, so lines
    # would be logged late and out of order.
    full_env = {"PYTHONUNBUFFERED": "1", **os.environ, **env}
    home = env.get("HOME") or os.path.expanduser("~")
    options: dict[str, Any] = shell_arguments(command, env.get("SHELL"))
    if WINDOWS:
        # Without this, every job flashes a console window.
        options["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        # Keeps Ctrl+C away from jobs, and lets kill_tree reach grandchildren.
        options["start_new_session"] = True
    return subprocess.Popen(
        **options,
        cwd=home if os.path.isdir(home) else None,
        env=full_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
    )


def kill_tree(process: subprocess.Popen[str]) -> None:
    """Stop a command and everything it started."""
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

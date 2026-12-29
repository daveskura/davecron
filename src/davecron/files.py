"""Where files live, and the lock that prevents running a crontab twice."""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from typing import IO

APP = "davecron"


def config_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming"
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / APP


def default_crontab() -> Path:
    return config_dir() / "crontab"


def _state_file(path: Path, suffix: str) -> Path:
    key = hashlib.sha256(os.path.normcase(path.resolve()).encode()).hexdigest()[:16]
    folder = config_dir() / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{key}.{suffix}"


def stop_file(path: Path) -> Path:
    """Creating this file asks the process running a crontab to stop.

    Windows has no signal that lets a background process shut down cleanly.
    """
    return _state_file(path, "stop")


def lock_crontab(path: Path) -> IO[str] | None:
    """Claim a crontab for this process, or return None if another has it."""
    return lock_file(_state_file(path, "lock"))


def lock_file(path: Path) -> IO[str] | None:
    """Lock a file, or return None if it is locked already.

    The lock lasts until the returned file is closed or the process ends,
    however it ends.
    """
    handle = open(path, "a+", encoding="utf-8")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def is_running(path: Path) -> bool:
    """Whether some process is running this crontab."""
    lock = lock_crontab(path)
    if lock is None:
        return True
    lock.close()
    return False

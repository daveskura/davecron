"""The command line tool."""

from __future__ import annotations

import argparse
import logging
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from itertools import islice
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from . import __version__, autostart
from .crontab import CrontabEntry, load_crontab, parse_crontab
from .expression import CronError, CronExpression
from .files import APP, default_crontab, is_running, lock_crontab, stop_file
from .localtime import LOCAL
from .process import WINDOWS
from .scheduler import Cron

logger = logging.getLogger("davecron")

_TEMPLATE = """\
# minute hour day-of-month month day-of-week  command
# 0 9 * * mon-fri  echo Good morning
"""


def _format(when: datetime) -> str:
    return when.strftime("%a %Y-%m-%d %H:%M %z")


class _Reloader:
    """Reloads the crontab when it changes, keeping the old jobs if it is bad."""

    def __init__(self, cron: Cron, path: Path) -> None:
        self.cron = cron
        self.path = path
        self.stamp = self._stat()

    def _stat(self) -> tuple[int, int] | None:
        try:
            info = self.path.stat()
        except OSError:
            return None
        return info.st_mtime_ns, info.st_size

    def __call__(self) -> None:
        stamp = self._stat()
        if stamp == self.stamp:
            return
        self.stamp = stamp
        try:
            entries = load_crontab(self.path)
        except (OSError, CronError) as error:
            logger.error("keeping the previous jobs, the crontab can't be loaded: %s", error)
            return
        self.cron.set_entries(entries)
        logger.info("reloaded %s: %d job(s)", self.path, len(entries))


def _run(args: argparse.Namespace) -> int:
    handler: logging.Handler = logging.StreamHandler()
    if args.log_file:
        handler = RotatingFileHandler(
            args.log_file, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[handler]
    )
    try:
        return _run_jobs(args.crontab, args.grace)
    except (CronError, OSError) as error:
        if args.log_file:  # there may be no terminal to show it on
            logger.error("%s", error)
        raise


def _run_jobs(path: Path, grace: float) -> int:
    cron = Cron()
    reloader = _Reloader(cron, path)
    entries = load_crontab(path)
    lock = lock_crontab(path)
    if lock is None:
        # is_running() in another process holds the lock for an instant.
        time.sleep(0.5)
        lock = lock_crontab(path)
    if lock is None:
        raise CronError(f"{path} is already being run by another process")
    stop = stop_file(path)

    def on_tick() -> None:
        if stop.exists():
            logger.info("asked to stop")
            cron.stop()
        else:
            reloader()

    with lock:
        stop.unlink(missing_ok=True)  # left over from a process that was killed
        cron.set_entries(entries)
        cron._on_tick = on_tick
        signal.signal(signal.SIGTERM, lambda *_: cron.stop())
        logger.info("running %d job(s) from %s", len(entries), path)
        cron.run()
        logger.info("stopping")
        cron.wait(grace)
        stop.unlink(missing_ok=True)
    return 0


def _until(condition: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.2)
    return True


def _stop(args: argparse.Namespace) -> int:
    path: Path = args.crontab
    if not is_running(path):
        print(f"{APP} is not running {path}")
        return 0
    stop_file(path).touch()
    print("Stopping; jobs in progress get a moment to finish...")
    if not _until(lambda: not is_running(path), 30):
        raise CronError("it has not stopped yet; a job may still be finishing")
    print("Stopped")
    return 0


def _install(args: argparse.Namespace) -> int:
    path = default_crontab()
    _create_if_missing(path)
    jobs = len(load_crontab(path))
    autostart.register()
    print(f"{APP} will start when you log in, with {jobs} job(s) from {path}")
    if is_running(path):
        print("It is already running, so nothing was started now.")
        return 0
    autostart.start_now()
    if not _until(lambda: is_running(path), 15):
        raise CronError(f"it did not start; look in {_log_hint()}")
    print(f"It is now running in the background. Log: {_log_hint()}")
    return 0


def _log_hint() -> str:
    return str(autostart.log_file()) if WINDOWS else f"journalctl --user -u {APP}"


def _uninstall(args: argparse.Namespace) -> int:
    if autostart.unregister():
        print(f"{APP} will no longer start when you log in")
    else:
        print(f"{APP} was not set to start when you log in")
    return _stop(argparse.Namespace(crontab=default_crontab()))


def _list(args: argparse.Namespace) -> int:
    entries = load_crontab(args.crontab)
    if not entries:
        print(f"No jobs in {args.crontab}")
    now = datetime.now(LOCAL)
    for entry in entries:
        print(f"{entry.schedule_text}  {entry.command}\n    next: {_next_text(entry, now)}")
    return 0


def _next_text(entry: CrontabEntry, now: datetime) -> str:
    if entry.schedule is None:
        return f"when {APP} starts"
    return _format(entry.schedule.next_after(now.astimezone(entry.timezone or LOCAL)))


def _check(args: argparse.Namespace) -> int:
    print(f"{args.crontab}: OK, {len(load_crontab(args.crontab))} job(s)")
    return 0


def _next(args: argparse.Namespace) -> int:
    expression = CronExpression(args.expression)
    for when in islice(expression.upcoming(datetime.now(LOCAL)), args.count):
        print(_format(when))
    return 0


def _add(args: argparse.Namespace) -> int:
    line = f"{args.schedule} {args.command}"
    if "\n" in line or len(parse_crontab(line, "new job")) != 1:
        raise CronError("a job must be a schedule and a one-line command")
    path: Path = args.crontab
    path.parent.mkdir(parents=True, exist_ok=True)
    old = path.read_text(encoding="utf-8-sig") if path.exists() else _TEMPLATE
    if old and not old.endswith("\n"):
        old += "\n"
    path.write_text(old + line + "\n", encoding="utf-8")
    print(f"Added to {path}")
    return 0


def _create_if_missing(path: Path) -> None:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_TEMPLATE, encoding="utf-8")


def _edit(args: argparse.Namespace) -> int:
    path: Path = args.crontab
    _create_if_missing(path)
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    if editor:
        command = [part.strip('"') for part in shlex.split(editor, posix=not WINDOWS)]
    elif WINDOWS:
        command = ["notepad"]
    else:
        command = [next((e for e in ("editor", "nano", "vi") if shutil.which(e)), "vi")]
    code = subprocess.run([*command, str(path)], check=False).returncode
    if code:
        raise CronError(f"the editor exited with code {code}")
    return _check(args)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=APP, description="Cron in pure Python, for Linux and Windows."
    )
    parser.add_argument("--version", action="version", version=f"{APP} {__version__}")
    commands = parser.add_subparsers(required=True, metavar="command")

    def command(name: str, handler: Any, text: str, file: bool = True) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=text, description=text)
        sub.set_defaults(handler=handler)
        if file:
            sub.add_argument(
                "-f", "--file", dest="crontab", type=Path, default=default_crontab(),
                help="crontab to use (default: %(default)s)",
            )
        return sub

    run = command("run", _run, "Run the jobs in a crontab until stopped.")
    run.add_argument("--log-file", help="write the log here instead of the terminal")
    run.add_argument("--grace", type=float, default=10.0, metavar="SECONDS",
                     help="how long running jobs may take to finish when stopping (default: 10)")
    command("stop", _stop, "Stop a running crontab, wherever it was started.")
    command("install", _install, "Start at login, and start now in the background.", file=False)
    command("uninstall", _uninstall, "Stop, and no longer start at login.", file=False)
    command("list", _list, "List jobs and when each runs next.")
    command("check", _check, "Check a crontab for mistakes.")
    command("edit", _edit, "Open the crontab in an editor, then check it.")
    add = command("add", _add, "Add a job to the crontab.")
    add.add_argument("schedule", help='such as "*/5 * * * *" or @daily')
    add.add_argument("command", help="the command, as one quoted argument")
    nxt = command("next", _next, "Show when an expression runs next.", file=False)
    nxt.add_argument("expression")
    nxt.add_argument("-n", "--count", type=int, default=5)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        code: int = args.handler(args)
        return code
    except FileNotFoundError as error:
        print(f"{APP}: {error.filename}: not found", file=sys.stderr)
    except (CronError, OSError) as error:
        print(f"{APP}: {error}", file=sys.stderr)
    return 1

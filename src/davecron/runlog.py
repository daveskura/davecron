"""The one place for what jobs print: a SQLite file with every run and line.

A single thread per process does the writing, many lines per transaction, so
that jobs printing at the same time neither wait for the disk nor lock each
other out. Other processes can read, and write their own runs, meanwhile.
"""

from __future__ import annotations

import logging
import os
import queue
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import IO, Any

from .files import config_dir, lock_file

logger = logging.getLogger("davecron")

KEEP_DAYS = 30
KEEP_MB = 500
# A run that prints more lines than this keeps its first ones and its last ones.
MAX_LINES = 50_000
_FIRST_LINES = 1_000
_FLUSH_SECONDS = 0.5
_BATCH = 1_000
_LOCK_SECONDS = 30

# How many months apart cleanups are. They are due on the first of the month.
CLEANUPS = {"month": 1, "quarter": 3}

STATUSES = ("running", "ok", "failed", "stopped", "interrupted")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job TEXT NOT NULL,
    schedule TEXT NOT NULL,   -- such as */5 * * * *
    command TEXT,             -- empty for a Python function
    started REAL NOT NULL,    -- seconds since 1970, UTC
    seconds REAL,
    status TEXT NOT NULL,
    exit_code INTEGER,
    out_lines INTEGER NOT NULL DEFAULT 0,
    err_lines INTEGER NOT NULL DEFAULT 0,
    owner TEXT NOT NULL       -- the process that recorded it
);
CREATE INDEX IF NOT EXISTS runs_started ON runs (started);
CREATE TABLE IF NOT EXISTS lines (
    run INTEGER NOT NULL,
    number INTEGER NOT NULL,
    time REAL NOT NULL,
    stream TEXT NOT NULL,     -- out or err
    text TEXT NOT NULL,
    PRIMARY KEY (run, number)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value REAL NOT NULL);
"""

_Operation = Callable[[sqlite3.Connection], Any]


def logs_file() -> Path:
    return config_dir() / "logs.db"


def _open(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Output can be private, so other users must not read it.
    os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
    db = sqlite3.connect(path, timeout=_LOCK_SECONDS, isolation_level=None)
    try:
        db.execute("PRAGMA synchronous = NORMAL")
        deadline = time.monotonic() + _LOCK_SECONDS
        while True:
            try:
                _prepare(db)
                return db
            except sqlite3.OperationalError as error:
                # When two processes prepare a new file at once, SQLite refuses
                # one of them right away, in spite of the timeout above.
                if "locked" not in str(error) or time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
    except BaseException:
        db.close()
        raise


def _prepare(db: sqlite3.Connection) -> None:
    """Set up a new file. Does nothing to one that is ready."""
    if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        db.execute("PRAGMA auto_vacuum = INCREMENTAL")  # must come before anything is stored
        db.execute("PRAGMA journal_mode = WAL")  # reading does not hold up writing
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'settings'").fetchone():
        with _transaction(db):
            for statement in _SCHEMA.split(";"):
                db.execute(statement)


@contextmanager
def _transaction(db: sqlite3.Connection) -> Iterator[None]:
    """Hold the write lock until the block ends; undo everything if it fails."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def _close_abandoned(db: sqlite3.Connection, path: Path) -> None:
    """Mark runs whose davecron died before they ended.

    Each process that records runs holds a lock file while it lives. The
    caller's transaction keeps new ones from appearing meanwhile.
    """
    alive = []
    for lock in (path.parent / "locks").glob("*.writer"):
        handle = lock_file(lock)
        if handle is None:
            alive.append(lock.stem)
            continue
        handle.close()
        try:
            lock.unlink(missing_ok=True)
        except OSError:
            pass
    count = "(SELECT count(*) FROM lines WHERE run = runs.id AND stream = '{}')"
    db.execute(
        f"UPDATE runs SET status = 'interrupted', out_lines = {count.format('out')},"
        f" err_lines = {count.format('err')}"
        f" WHERE status = 'running' AND owner NOT IN ({','.join('?' * len(alive))})",
        alive,
    )


def _settings(db: sqlite3.Connection) -> dict[str, float]:
    saved = dict(db.execute("SELECT name, value FROM settings").fetchall())
    return {"days": KEEP_DAYS, "mb": KEEP_MB, "months": 1, **saved}


def _save_settings(db: sqlite3.Connection, **values: float | None) -> None:
    with _transaction(db):
        for name, value in values.items():
            if value is not None:
                db.execute("REPLACE INTO settings VALUES (?, ?)", (name, value))


def _pragma(db: sqlite3.Connection, name: str) -> int:
    return int(db.execute(f"PRAGMA {name}").fetchone()[0])


def _used_bytes(db: sqlite3.Connection) -> int:
    pages = _pragma(db, "page_count") - _pragma(db, "freelist_count")
    return pages * _pragma(db, "page_size")


def maintain() -> int:
    """Delete runs over the limits, shrink the file, and return how many went.

    It works in small steps, so that jobs can save their output in between.
    """
    if not logs_file().exists():
        return 0
    deleted = 0
    with _reading() as db:
        settings = _settings(db)
        days, megabytes = settings["days"], settings["mb"]
        oldest = time.time() - days * 86400 if days else 0
        too_big = bool(megabytes) and _used_bytes(db) > megabytes * 1e6
        ended = db.execute(
            "SELECT id, started FROM runs WHERE status != 'running' ORDER BY started"
        ).fetchall()
        for run, started in ended:
            # Going a little under the limit saves doing this again right away.
            too_big = too_big and _used_bytes(db) > megabytes * 0.9e6
            if started >= oldest and not too_big:
                break
            with _transaction(db):
                db.execute("DELETE FROM lines WHERE run = ?", (run,))
                db.execute("DELETE FROM runs WHERE id = ?", (run,))
            deleted += 1
        # Deleting only marks space as free. These two give it back to the disk.
        while free := _pragma(db, "freelist_count"):
            db.execute("PRAGMA incremental_vacuum(2000)").fetchall()
            if _pragma(db, "freelist_count") >= free:
                break
        _save_settings(db, cleaned=time.time())
        db.execute("PRAGMA busy_timeout = 1000")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    return deleted


def _period(when: datetime, months: float) -> int:
    """Numbers the months, or quarters, so that two times can be compared."""
    return int((when.year * 12 + when.month - 1) // months)


def _cleanup_due() -> bool:
    """Whether a month (or quarter) has begun since the last cleanup.

    Comparing with the last one, not waiting for a moment, means that a cleanup
    missed while the computer was off is done when davecron next runs.
    """
    if not logs_file().exists():
        return False
    with _reading() as db:
        settings = _settings(db)
        now = time.time()
        if "cleaned" not in settings:  # new logs: count from today
            _save_settings(db, cleaned=now)
            return False
        months = settings["months"]
        return _period(_when(now), months) > _period(_when(settings["cleaned"]), months)


def maintain_if_due() -> None:
    """The scheduled form of :func:`maintain`, which logs instead of raising."""
    try:
        if _cleanup_due():
            logger.info("log cleanup: deleted %d old run(s)", maintain())
    except (OSError, sqlite3.Error) as error:
        logger.warning("log cleanup failed: %s", error)


class _Writer(threading.Thread):
    """Applies operations to the database, in order and in batches."""

    def __init__(self, path: Path) -> None:
        super().__init__(name="davecron-logs", daemon=True)
        self.path = path
        self.owner = ""
        self._lock: IO[str] | None = None
        # When this is full, jobs that print wait, instead of filling the memory.
        self._queue: queue.Queue[tuple[_Operation, Future[Any] | None]] = queue.Queue(10_000)

    def post(self, operation: _Operation) -> None:
        self._queue.put((operation, None))

    def call(self, operation: _Operation) -> Any:
        """Wait until the operation, and everything before it, is saved."""
        future: Future[Any] = Future()
        self._queue.put((operation, future))
        return future.result()

    def _batch(self) -> list[tuple[_Operation, Future[Any] | None]]:
        items = [self._queue.get()]
        end = time.monotonic() + _FLUSH_SECONDS
        while items[-1][1] is None and len(items) < _BATCH:
            try:
                items.append(self._queue.get(timeout=max(0.0, end - time.monotonic())))
            except queue.Empty:
                break
        return items

    def run(self) -> None:
        db: sqlite3.Connection | None = None
        while True:
            items = self._batch()
            try:
                if db is not None and not self.path.exists():
                    db.close()  # somebody deleted the logs, so start again
                    db = None
                if db is None:
                    self._lock = None
                    db = _open(self.path)
                with _transaction(db):
                    if self._lock is None:
                        self._register(db)
                    results = [operation(db) for operation, _ in items]
            except Exception as error:  # a full disk, say, must not break the jobs
                logger.warning("can't save job output in %s: %s", self.path, error)
                for _, future in items:
                    if future:
                        future.set_exception(error)
            else:
                for (_, future), result in zip(items, results, strict=True):
                    if future:
                        future.set_result(result)

    def _register(self, db: sqlite3.Connection) -> None:
        _close_abandoned(db, self.path)
        owner = uuid.uuid4().hex
        folder = self.path.parent / "locks"
        folder.mkdir(exist_ok=True)
        self._lock = lock_file(folder / f"{owner}.writer")
        self.owner = owner


_writers: dict[tuple[Path, int], _Writer] = {}
_writers_lock = threading.Lock()


def _writer() -> _Writer:
    key = logs_file(), os.getpid()  # a forked process needs a thread of its own
    with _writers_lock:
        if key not in _writers:
            _writers[key] = _Writer(key[0])
            _writers[key].start()
        return _writers[key]


class RunLog:
    """Records one run. Never raises: if saving fails, the job goes on without."""

    def __init__(self, job: str, command: str | None, schedule: str) -> None:
        self._writer = writer = _writer()
        self._lock = threading.Lock()
        self._number = 0
        self._counts = {"out": 0, "err": 0}
        self.id: int | None = None  # never used again for another run
        self._owner = ""
        started = time.time()
        self._began = time.monotonic()

        def insert(db: sqlite3.Connection) -> tuple[int | None, str]:
            cursor = db.execute(
                "INSERT INTO runs (job, schedule, command, started, status, owner)"
                " VALUES (?, ?, ?, ?, 'running', ?)",
                (_clean(job), schedule, command and _clean(command), started, writer.owner),
            )
            return cursor.lastrowid, writer.owner

        try:
            self.id, self._owner = writer.call(insert)
        except Exception:
            pass  # the writer has logged it

    def write(self, stream: str, line: str) -> None:
        if self.id is None:
            return
        with self._lock:
            self._number = number = self._number + 1
            self._counts[stream] += 1
            row = (self.id, number, time.time(), stream, _clean(line.rstrip("\r\n")))
            self._writer.post(
                lambda db: db.execute("INSERT OR IGNORE INTO lines VALUES (?, ?, ?, ?, ?)", row)
            )
            if number > MAX_LINES and number % 100 == 0:
                middle = (self.id, _FIRST_LINES, number - (MAX_LINES - _FIRST_LINES))
                self._writer.post(lambda db: db.execute(
                    "DELETE FROM lines WHERE run = ? AND number > ? AND number <= ?", middle
                ))

    def finish(self, status: str, exit_code: int | None = None) -> None:
        """Save how the run ended. When this returns, all its lines are saved too."""
        if self.id is None:
            return
        values = (status, exit_code, time.monotonic() - self._began,
                  self._counts["out"], self._counts["err"], self.id, self._owner)
        try:
            self._writer.call(lambda db: db.execute(
                "UPDATE runs SET status = ?, exit_code = ?, seconds = ?, out_lines = ?,"
                " err_lines = ? WHERE id = ? AND owner = ?", values
            ))
        except Exception:
            pass  # the writer has logged it


def _clean(text: str) -> str:
    return text.encode("utf-8", "replace").decode("utf-8")


@dataclass(frozen=True)
class Run:
    """One recorded run."""

    id: int
    job: str
    schedule: str
    command: str | None
    started: datetime
    seconds: float | None
    status: str
    exit_code: int | None
    out_lines: int
    err_lines: int

    @property
    def result(self) -> str:
        if self.status == "failed" and self.exit_code is not None:
            return f"failed ({self.exit_code})"
        return self.status


@dataclass(frozen=True)
class Line:
    """One line that a run printed. Numbers skip where lines were left out."""

    number: int
    time: datetime
    stream: str
    text: str


def _when(timestamp: float) -> datetime:
    return datetime.fromtimestamp(timestamp).astimezone()


@contextmanager
def _reading() -> Iterator[sqlite3.Connection]:
    db = _open(logs_file())
    try:
        yield db
    finally:
        db.close()


def _query(where: str, values: Iterable[object]) -> list[Run]:
    if not logs_file().exists():
        return []
    with _reading() as db:
        if db.execute("SELECT 1 FROM runs WHERE status = 'running'").fetchone():
            with _transaction(db):
                _close_abandoned(db, logs_file())
        rows = db.execute(
            "SELECT id, job, schedule, command, started, seconds, status, exit_code,"
            f" out_lines, err_lines FROM runs {where}", tuple(values),
        ).fetchall()
    return [
        Run(id, job, schedule, command, _when(started), seconds, status, code, out, err)
        for id, job, schedule, command, started, seconds, status, code, out, err in rows
    ]


def find_run(run_id: int) -> Run | None:
    runs = _query("WHERE id = ?", [run_id])
    return runs[0] if runs else None


def find_runs(
    *,
    job: str | None = None,
    schedule: str | None = None,
    status: str | None = None,
    days: float | None = None,
    text: str | None = None,
    before: int | None = None,
    limit: int | None = None,
) -> list[Run]:
    """Runs that match every given filter, newest first."""
    pattern = None
    if text:
        for special in "\\%_":
            text = text.replace(special, "\\" + special)
        pattern = f"%{text}%"
    tests: list[str] = []
    values: list[object] = []
    for test, value in (
        ("job = ?", job),
        ("schedule = ?", schedule),
        ("status = ?", status),
        ("started >= ?", None if days is None else time.time() - days * 86400),
        ("id < ?", before),
        ("EXISTS (SELECT 1 FROM lines WHERE run = runs.id AND text LIKE ? ESCAPE '\\')", pattern),
    ):
        if value is not None:
            tests.append(test)
            values.append(value)
    where = f"WHERE {' AND '.join(tests)}" if tests else ""
    values.append(-1 if limit is None else limit)
    return _query(f"{where} ORDER BY id DESC LIMIT ?", values)


def find_lines(run: Run, *, stream: str | None = None, last: int | None = None) -> list[Line]:
    """What a run printed, in the order it arrived, or only the ``last`` lines."""
    with _reading() as db:
        rows = db.execute(
            "SELECT number, time, stream, text FROM lines"
            " WHERE run = ? AND stream = coalesce(?, stream) ORDER BY number DESC LIMIT ?",
            (run.id, stream, -1 if last is None else last),
        ).fetchall()
    return [Line(number, _when(at), stream, text) for number, at, stream, text in reversed(rows)]


def cleanup_settings(
    days: float | None = None, megabytes: float | None = None, every: str | None = None
) -> tuple[float, float, str]:
    """Change what cleanups delete and how often they run, if asked.

    Returns the settings. For ``days`` and ``megabytes``, 0 means no limit.
    """
    with _reading() as db:
        _save_settings(db, days=days, mb=megabytes, months=CLEANUPS[every] if every else None)
        settings = _settings(db)
    names = {months: name for name, months in CLEANUPS.items()}
    return settings["days"], settings["mb"], names[int(settings["months"])]


@dataclass(frozen=True)
class JobReport:
    """How the runs of one job on one schedule went."""

    job: str
    schedule: str
    runs: int
    ok: int
    failed: int
    cut_short: int
    average: float | None
    longest: float | None
    last: Run


def report(runs: Iterable[Run]) -> list[JobReport]:
    """Summarize runs, given newest first, per job and schedule. Jobs with failures lead."""
    groups: dict[tuple[str, str], list[Run]] = {}
    for run in runs:
        groups.setdefault((run.job, run.schedule), []).append(run)
    reports = []
    for (job, schedule), group in groups.items():
        times = [run.seconds for run in group if run.seconds is not None]
        count = [run.status for run in group].count
        reports.append(JobReport(
            job, schedule, len(group), count("ok"), count("failed"),
            count("stopped") + count("interrupted"),
            sum(times) / len(times) if times else None, max(times, default=None), group[0],
        ))
    return sorted(reports, key=lambda item: (-item.failed, item.job, item.schedule))


def duration(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    if seconds < 60:
        return f"{seconds:.1f}s"
    return str(timedelta(seconds=round(seconds)))

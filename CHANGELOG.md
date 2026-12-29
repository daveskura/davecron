# Changelog

## 0.3.0 (unreleased)

- Every run, and every line it writes to stdout or stderr, is now saved in one
  standard place: the SQLite file `logs.db` next to your crontab. Every run has its
  own number, which also appears in davecron's own log.
- davecron cleans up the logs monthly, or quarterly if you prefer: it deletes runs over
  30 days old, and the oldest above 500 MB. `davecron cleanup` does it right away and
  changes the limits and the schedule.
- `davecron viewer` browses, searches and reports on past runs in your web browser.
  `davecron logs` and `davecron report` do the same in the terminal.
- `--log-file`, which `davecron install` uses on Windows, no longer repeats what jobs
  print. In the terminal, lines from stderr are marked `!` instead of `|`.
- Jobs run with `PYTHONUNBUFFERED=1`, so that lines from Python programs are logged
  when they are printed.

## 0.2.0 (2026-12-28)

- `davecron install` and `davecron uninstall` start davecron in the background at
  login, on Linux and Windows.
- `davecron stop` stops a running davecron cleanly.
- `--log-file` starts a new file at 1 MB and keeps the last three.

## 0.1.0 (2026-12-28)

First version: cron expressions, crontab files, scheduler, command line tool.

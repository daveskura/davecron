# davecron

Imagine, cron in pure Python!! The same crontab file, and the same code, run on Linux and
Windows. There is nothing to compile and no system cron or Task Scheduler
underneath.

```
pip install davecron
```

Needs Python 3.10 or later. On Windows, use Python from python.org if you want
davecron to start by itself; Python from the Microsoft Store can't do that.

Every run and everything it prints is recorded, and `davecron viewer` shows it in your
web browser:

![The log viewer: a report per job, and the list of runs with one failure in red](https://raw.githubusercontent.com/daveskura/davecron/main/docs/log-viewer.png)

## Why davecron

| | davecron | System cron | Windows Task Scheduler |
| --- | --- | --- | --- |
| Runs on | Linux and Windows, with the same crontab | Linux and other Unix systems | Windows |
| Jobs are kept in | One text file | One text file per user | A task for each job, set up in a window or with commands |
| What a job printed | Saved for every run, searchable | Sent by local mail, if that is set up | Not saved, unless the job writes it to a file |
| Past runs | Report per job, with failures and run times | Start times in the system log | A history of events, off by default |
| Use from Python code | Yes | No | No |

The built-in tools are the better choice if jobs must run as other users or wake the
computer from sleep, or if a run missed while the computer was off must be caught up,
which Task Scheduler and anacron can do. davecron runs jobs only as you, and skips
missed runs.

## Quick start

Add a job, then try it in your terminal. Ctrl+C stops it.

```
davecron add "* * * * *" "echo hello"
davecron run
```

Once you are happy with it, let it run in the background and start whenever you
log in:

```
davecron install
```

## Commands

| Command | What it does |
| --- | --- |
| `davecron add SCHEDULE COMMAND` | Add a job |
| `davecron list` | Show jobs and when each runs next |
| `davecron edit` | Open the crontab in your editor to change or remove jobs, then check it |
| `davecron check` | Check the crontab for mistakes |
| `davecron next EXPRESSION` | Show when an expression runs next |
| `davecron viewer` | Browse logs and reports in your web browser |
| `davecron logs` | List past runs; `davecron logs 12` shows what run 12 printed |
| `davecron report` | Summarize past runs per job |
| `davecron cleanup` | Delete old logs now, or change how much is kept and how often it is cleaned up |
| `davecron run` | Run the jobs in this terminal until stopped |
| `davecron stop` | Stop davecron, wherever it was started |
| `davecron install` | Run in the background now and at every login |
| `davecron uninstall` | Stop, and no longer start at login |

`davecron COMMAND --help` lists the options. `add`, `list`, `edit`, `check`,
`run` and `stop` take `-f FILE` to use a crontab other than your default one.
`run --log-file FILE` writes the log to a file.

## The crontab

Your jobs are in a text file, `~/.config/davecron/crontab` on Linux and
`%APPDATA%\davecron\crontab` on Windows. A running davecron picks up changes
within a few seconds. If the new version has a mistake, it logs the problem and
keeps the previous jobs.

```
# Settings apply to the jobs below them
BACKUP_DIR=/srv/backups

*/15 * * * *     python /home/me/sync.py
0 9 * * mon-fri  echo Good morning

CRON_TZ=Europe/London
@daily           python /home/me/report.py
```

Jobs start in your home directory, so use full paths for files elsewhere.

### Schedules

```
minute (0-59)  hour (0-23)  day of month (1-31)  month (1-12)  day of week (0-7)
```

| Example | Runs |
| --- | --- |
| `*/5 * * * *` | every 5 minutes |
| `30 2 * * *` | every day at 02:30 |
| `0 9-17 * * mon-fri` | every hour from 9:00 to 17:00 on weekdays |
| `0 0 1,15 * *` | at midnight on the 1st and 15th |
| `10-50/10 * * * *` | at 10, 20, 30, 40 and 50 minutes past each hour |

Months and days can be names (`jan`, `mon`), and Sunday is 0 or 7. If both day
fields are restricted, a day matches when either does.

The shortcuts are `@hourly`, `@daily`, `@midnight`, `@weekly`, `@monthly`,
`@yearly`, `@annually` and `@reboot`. `@reboot` runs once each time davecron
starts.

### Settings

`NAME=value` sets an environment variable for the jobs below it. Two names are
special:

- `CRON_TZ=Europe/London` sets the time zone for the schedules below it.
- `SHELL` picks the shell. The default is `/bin/sh` on Linux and `cmd.exe` on
  Windows, where `SHELL=powershell` also works. A shell that isn't found on
  Windows falls back to `cmd.exe`.

## Logs

Every line a job prints is saved in one place, a SQLite file next to your default
crontab: `~/.config/davecron/logs.db` on Linux and `%APPDATA%\davecron\logs.db` on
Windows. That holds however davecron was started and whichever crontab it runs. Every
run gets its own number, which is never used for another run. Each line is stored
with the number of the run that printed it, its time, and whether it came from stdout
or stderr, so runs stay apart even if they overlap and print the same. The run also
records its job and schedule.

```
davecron viewer
```

That opens a page in your web browser with a report per job and schedule (runs, failures,
average and longest time) and the list of runs, which you can filter by job, status,
date and text in the output. Only your own computer can reach it, and Ctrl+C closes
it. In a terminal, use these instead:

```
davecron logs                    the last 20 runs
davecron logs 12                 what run 12 printed
davecron logs --failed           only failures
davecron logs --search timeout   only runs that printed "timeout"
davecron report --days 30        totals per job
```

Each run has its own page, with errors in red:

![A failed run: three connection timeouts, then an error](https://raw.githubusercontent.com/daveskura/davecron/main/docs/failed-run.png)

A run is *ok* if its exit code was 0, *failed* if not, *stopped* if davecron was
stopped before it ended, and *interrupted* if davecron itself was killed or the
computer went down. Even then, everything up to the last second or so is saved.

davecron cleans up at the start of each month. It deletes runs older than 30 days, and
the oldest runs if the file is over 500 MB, and then shrinks the file. If the computer
is off at that time, it is done when davecron next runs. Between cleanups nothing is
deleted, so runs can be up to two months old and the file can grow past 500 MB.

```
davecron cleanup                       clean up right now
davecron cleanup --every quarter       clean up in January, April, July and October
davecron cleanup --days 90 --mb 1000   change the limits
```

The last two also clean up right away.

A run that prints more than 50,000 lines keeps its first 1,000 and its last ones.

To query the logs yourself, open the file with any SQLite tool. The tables are `runs`
and `lines`:

```sql
SELECT runs.id, runs.job, lines.text FROM lines JOIN runs ON runs.id = lines.run
WHERE lines.stream = 'err' ORDER BY lines.time DESC LIMIT 20;
```

Python programs normally hold back their output when it isn't going to a terminal,
which would make those times wrong. davecron sets `PYTHONUNBUFFERED=1` for jobs to
prevent that; put `PYTHONUNBUFFERED=` in the crontab if you don't want it.

## Running in the background

`davecron install` needs no administrator rights and always uses your default
crontab. It makes one change outside davecron's own folder:

| | Windows | Linux |
| --- | --- | --- |
| What it adds | A startup entry named `davecron`, which Task Manager can switch off | A systemd user service, `~/.config/systemd/user/davecron.service` |
| Where davecron's own log is | `%APPDATA%\davecron\davecron.log` | `journalctl --user -u davecron` |

That log says when jobs started and ended; what they printed is in the [logs](#logs).
The Windows one starts a new file at 1 MB and keeps the last three.

On Linux, the service's `PATH` can be shorter than your shell's. If a command
isn't found, set `PATH=` in the crontab. To start at boot, before anyone logs in,
also run `loginctl enable-linger`.

## What to expect

- **Load.** davecron sleeps between jobs. Idle, it uses about 20 MB of memory
  and almost no processor time, measured on Linux. Your jobs use whatever they
  need.
- **Slow jobs.** A job starts on schedule even if its previous run is still
  going, as in standard cron. If a job can take longer than the time between its
  runs, space it out, or use `overlap=False` from Python.
- **Missed runs.** Runs missed while the computer is off or asleep are skipped.
- **Clock changes.** A job set for a time of day runs once. If its time falls in
  the skipped hour, it runs an hour later. Jobs with `*` in the minute or hour
  field follow elapsed time.
- **Stopping.** Jobs in progress get 10 seconds to finish, then are stopped.
  `run --grace SECONDS` changes that.

Unlike system cron, davecron has no user column and sends no mail: jobs run as
you, with the environment davecron was started with, and their output goes to the
[logs](#logs). `%` has no special meaning, so `%PATH%` works on Windows. On Linux, `\%` is
still accepted as `%`.

## Use it from Python

```python
import logging
from davecron import Cron

logging.basicConfig(level=logging.INFO)  # shows what runs, and any errors
cron = Cron()

@cron.job("*/5 * * * *", overlap=False)
def sync():
    print("syncing")

cron.add("@daily", "python backup.py")  # a string is a shell command

cron.run()  # until Ctrl+C
```

`overlap=False` skips a run while the previous one is still going. To use a time
zone other than the computer's, pass one: `Cron(timezone=ZoneInfo("Asia/Tokyo"))`.

Runs started from Python are saved in the same [logs](#logs), including the error if
a function fails. What a function prints is not captured, only what commands print.
`Cron(logs=False)` turns this off.

To keep your own program running alongside the jobs, use a background thread:

```python
cron.start()
...
cron.stop()
cron.wait()  # lets running jobs finish
```

You can also work with expressions on their own:

```python
from datetime import datetime
from davecron import CronExpression

CronExpression("0 9 * * mon-fri").next_after(datetime.now())
```

## Troubleshooting

**`davecron install` says "It is already running, so nothing was started now".** That is
fine, unless you have just upgraded: the old version is then still the one running.
Restart it:

```
davecron stop
davecron install
```

**`davecron run` says the crontab "is already being run by another process".** davecron
is running in the background or in another terminal. `davecron stop` stops it.

**The `davecron` command isn't found.** Use `python -m davecron` instead, for example
`python -m davecron list`. On Windows this happens if Python's `Scripts` folder isn't
in your `PATH`.

**A job fails, but its command works in a terminal.** See what it printed with
`davecron logs --failed` and `davecron logs NUMBER`. Usually it needs full paths,
because jobs start in your home directory, or a longer `PATH=` in the crontab.

**A job didn't run.** `davecron list` shows when each job runs next, but doesn't mean that
davecron is running; `davecron install` starts it if it isn't. Runs missed while the
computer was off or asleep are skipped.

**`davecron logs` finds no runs.** Either no job has run yet, or a version before 0.3.0
is still running. Restart it as above.

**`davecron install` says that Python from the Microsoft Store can't change startup
settings.** Install Python from [python.org](https://www.python.org/downloads/), then
davecron with that Python.

**`davecron install` says that it needs systemd.** Your Linux doesn't use it, as in most
containers. Have whatever starts programs there run `davecron run`.

Still stuck? [Open an issue](https://github.com/daveskura/davecron/issues).

## Upgrade or remove

To upgrade, stop davecron first so that the new version is the one running:

```
davecron stop
pip install -U davecron
davecron install
```

To remove it, run `davecron uninstall` before `pip uninstall`, or the startup
entry is left behind:

```
davecron uninstall
pip uninstall davecron
```

Your crontab and logs (`logs.db`) stay in `~/.config/davecron` or `%APPDATA%\davecron`. Delete
that folder if you don't want them.

## Development

This part is only for changing davecron's own code. You don't need it to use davecron.

The commands below use [uv](https://docs.astral.sh/uv/), a free tool that runs Python
projects. The first time, it sets up a separate environment in the `.venv` folder with
everything davecron's tests need, so there is nothing else to install.
[Install uv](https://docs.astral.sh/uv/getting-started/installation/), then get the code:

```
git clone https://github.com/daveskura/davecron
cd davecron
```

Run these in that folder before opening a pull request. GitHub runs the same checks on
Windows and Linux.

| Command | What it does |
| --- | --- |
| `uv run pytest` | Runs the tests |
| `uv run ruff check` | Looks for common mistakes and style problems |
| `uv run mypy` | Checks that values have the types the code expects |

To try your changed version, run `uv run davecron` followed by any command, such as
`uv run davecron list`. It uses your real crontab and logs.

## Releasing

For each release:

1. In a pull request, change `__version__` in `src/davecron/__init__.py` and add the
   version and date to `CHANGELOG.md`.
2. When its checks are green, press **Merge pull request**, then **Confirm merge**. Make
   sure that the pull request now says **Merged**: a release is made from what is in
   `main`.
3. Open [a new GitHub release](https://github.com/daveskura/davecron/releases/new), enter a
   new tag that matches the version, such as `v0.3.0`, with `main` as the target, and press
   **Publish release**.
4. Wait for the [Release workflow](https://github.com/daveskura/davecron/actions/workflows/release.yml)
   to turn green. It runs the tests, checks that the tag matches the version, and uploads to
   [PyPI](https://pypi.org/project/davecron/).

If you published before merging, the workflow fails with a version mismatch and nothing is
uploaded. To put it right:

1. Merge the pull request.
2. Delete the release, on its page under
   [Releases](https://github.com/daveskura/davecron/releases).
3. Delete the tag too, under [Tags](https://github.com/daveskura/davecron/tags). Otherwise the
   new release uses the old code again.
4. Publish the release again.

A version that has reached PyPI can't be uploaded again, even after deleting it there. Fix
the problem and release the next version instead.

PyPI already trusts this repository's `release.yml` workflow to upload, so there is no
password or token, and nothing to set up on PyPI for a release.

## License

MIT

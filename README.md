# davecron

Imagine, cron in pure Python!! The same crontab file, and the same code, run on Linux and
Windows. There is nothing to compile and no system cron or Task Scheduler
underneath.

```
pip install davecron
```

Needs Python 3.10 or later. On Windows, use Python from python.org if you want
davecron to start by itself; Python from the Microsoft Store can't do that.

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

## Running in the background

`davecron install` needs no administrator rights and always uses your default
crontab. It makes one change outside davecron's own folder:

| | Windows | Linux |
| --- | --- | --- |
| What it adds | A startup entry named `davecron`, which Task Manager can switch off | A systemd user service, `~/.config/systemd/user/davecron.service` |
| Where the log is | `%APPDATA%\davecron\davecron.log` | `journalctl --user -u davecron` |

The Windows log starts a new file at 1 MB and keeps the last three.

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
log. `%` has no special meaning, so `%PATH%` works on Windows. On Linux, `\%` is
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

Your crontab and logs stay in `~/.config/davecron` or `%APPDATA%\davecron`. Delete
that folder if you don't want them.

## Development

```
uv run pytest
uv run ruff check
uv run mypy
```

## Releasing

Once only: on PyPI, add a pending trusted publisher at
<https://pypi.org/manage/account/publishing/> with project `davecron`, owner
`daveskura`, repository `davecron`, workflow `release.yml` and environment
`pypi`.

For each release, change `__version__` in `src/davecron/__init__.py`, update the
changelog, merge, then publish a
[GitHub release](https://github.com/daveskura/davecron/releases/new) with a matching
tag such as `v0.2.0`. That runs the tests and uploads to PyPI.

## License

MIT

# davecron

Imagine, cron in pure Python! The same crontab file, and the same code, run on Linux and
Windows. There is nothing to compile and no system cron or Task Scheduler
underneath.

```
pip install davecron
```

Needs Python 3.10 or later.

## Run a crontab

```
davecron add "*/5 * * * *" "python sync.py"
davecron add "0 9 * * mon-fri" "echo Good morning"
davecron list
davecron run
```

`run` stays in the foreground, logs each job's output, and picks up changes to
the crontab within a few seconds. The crontab is a text file:
`~/.config/davecron/crontab` on Linux and `%APPDATA%\davecron\crontab` on
Windows. Use `-f FILE` with any command for a different one.

| Command | What it does |
| --- | --- |
| `run` | Run the jobs until stopped |
| `install` / `uninstall` | Start in the background at login, or undo that |
| `stop` | Stop davecron, wherever it was started |
| `list` | Show jobs and when each runs next |
| `add SCHEDULE COMMAND` | Add a job |
| `edit` | Open the crontab in your editor, then check it |
| `check` | Check the crontab for mistakes |
| `next EXPRESSION` | Show when an expression runs next |

## Use it from Python

```python
from davecron import Cron

cron = Cron()

@cron.job("*/5 * * * *", overlap=False)
def sync():
    ...

cron.add("@daily", "python backup.py")  # a string is a shell command

cron.run()  # or cron.start() for a background thread
```

You can also work with expressions on their own:

```python
from datetime import datetime
from davecron import CronExpression

CronExpression("0 9 * * mon-fri").next_after(datetime.now())
```

## Schedules

```
minute (0-59)  hour (0-23)  day of month (1-31)  month (1-12)  day of week (0-7)
```

Fields take `*`, lists (`1,15`), ranges (`9-17`), steps (`*/5`, `10-50/10`) and
names (`jan`, `mon`). Sunday is 0 or 7. If both day fields are restricted, a day
matches when either does. The shortcuts are `@hourly`, `@daily`, `@midnight`,
`@weekly`, `@monthly`, `@yearly`, `@annually` and `@reboot`.

`NAME=value` lines set environment variables for the jobs below them. `SHELL`
picks the shell, and `CRON_TZ=Europe/London` sets the time zone for the jobs
below it.

## Differences from system cron

- Jobs run as you, with the environment `davecron run` was started with. There
  is no user column and no mail; output goes to the log.
- `@reboot` runs when `davecron run` starts, not when the computer does.
- `%` has no special meaning, so `%PATH%` works on Windows. On Linux, `\%` is
  still accepted as `%`.
- Jobs use `/bin/sh` on Linux and `cmd.exe` on Windows. A `SHELL` that does not
  exist on Windows falls back to `cmd.exe`.

When clocks change, a job set for a time of day runs once: a time in the skipped
hour runs an hour later. Jobs with `*` in the minute or hour field follow
elapsed time. Runs missed while the computer is off or asleep are skipped.

## Start it automatically

```
davecron install
```

This starts davecron in the background now and every time you log in, without
administrator rights. It uses your default crontab, so `davecron add` and
`davecron edit` take effect on their own. `davecron uninstall` stops it and
undoes this.

On Windows it is a startup entry that you can also switch off in Task Manager,
and the log is `%APPDATA%\davecron\davecron.log`. Python from the Microsoft Store
can't add startup entries, so use Python from python.org.

On Linux it is a systemd user service, and `journalctl --user -u davecron` shows
the log. Jobs get the service's `PATH`, which can be shorter than your shell's;
set `PATH=` in the crontab if a command isn't found. To start at boot, before
anyone logs in, also run `loginctl enable-linger`.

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
changelog, merge, then push a matching tag such as `v0.1.0`.

## License

MIT

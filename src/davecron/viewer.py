"""The log viewer: a small web server that only this computer can reach."""

from __future__ import annotations

import re
import secrets
import sqlite3
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from .files import APP
from .runlog import (
    STATUSES,
    Line,
    Run,
    duration,
    find_lines,
    find_run,
    find_runs,
    logs_file,
    report,
)

_PAGE = 100
_SHOWN = 2_000  # lines on a run's page; the rest is a click away
_PERIODS = {"1": "Last 24 hours", "7": "Last 7 days", "30": "Last 30 days", "": "All"}

_STYLE = """
:root { color-scheme: light dark; --line: #8884; --soft: #8881; --dim: #777;
  --good: #18794e; --bad: #c62a2f; --busy: #0b68cb; }
@media (prefers-color-scheme: dark) {
  :root { --dim: #999; --good: #4cc38a; --bad: #ff8589; --busy: #70b8ff; } }
body { font: 15px/1.5 system-ui, sans-serif; max-width: 1200px; margin: 0 auto; padding: 24px; }
h1 { font-size: 22px; margin: 0 0 16px; overflow-wrap: anywhere; }
h2 { font-size: 16px; margin: 28px 0 8px; }
a { color: var(--busy); text-decoration: none; } a:hover { text-decoration: underline; }
.dim { color: var(--dim); }
form { display: flex; flex-wrap: wrap; gap: 8px; align-items: end; }
label { font-size: 13px; color: var(--dim); display: grid; gap: 2px; }
select, input, button { font: inherit; padding: 5px 8px; max-width: 280px; }
.wide { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 6px 12px 6px 0; border-bottom: 1px solid var(--line);
  white-space: nowrap; }
th { font-size: 13px; font-weight: 600; color: var(--dim); }
.num { text-align: right; }
.job { font-family: ui-monospace, Consolas, monospace; font-size: 13px; width: 100%;
  max-width: 380px; overflow: hidden; text-overflow: ellipsis; }
.ok { color: var(--good); } .failed { color: var(--bad); font-weight: 600; }
.running { color: var(--busy); }
pre .err { color: var(--bad); } pre .time { color: var(--dim); user-select: none; }
pre { font: 13px/1.5 ui-monospace, Consolas, monospace; background: var(--soft); padding: 12px;
  border: 1px solid var(--line); border-radius: 6px; white-space: pre-wrap;
  overflow-wrap: anywhere; margin: 0; }
"""


def _document(title: str, body: str, refresh: bool = False) -> str:
    again = '<meta http-equiv="refresh" content="3">' if refresh else ""
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width">'
        f"{again}<title>{escape(title)}</title><style>{_STYLE}</style></head>"
        f"<body>{body}</body></html>"
    )


def _status(run: Run) -> str:
    return f'<span class="{run.status}">{escape(run.result)}</span>'


def _options(choices: dict[str, str], chosen: str) -> str:
    return "".join(
        f'<option value="{escape(value)}"{" selected" * (value == chosen)}>{escape(text)}</option>'
        for value, text in choices.items()
    )


class _Pages:
    """Builds the pages. ``root`` starts every link."""

    def __init__(self, root: str) -> None:
        self.root = root

    def _link(self, **query: str) -> str:
        given = {name: value for name, value in query.items() if value or name == "days"}
        return escape(f"{self.root}?{urlencode(given)}")

    def index(self, query: dict[str, str]) -> str:
        days = query.get("days", "7")
        if days not in _PERIODS:
            days = "7"
        job, text = query.get("job", ""), query.get("text", "")
        schedule = query.get("schedule", "")
        status = query.get("status", "")
        if status not in STATUSES:
            status = ""
        before = query.get("before", "")
        limit = int(days) if days else None
        period = find_runs(days=limit)
        found = find_runs(
            days=limit, job=job or None, schedule=schedule or None, status=status or None,
            text=text or None,
            before=int(before) if re.fullmatch(r"\d{1,18}", before) else None, limit=_PAGE + 1,
        )
        jobs = {"": "All jobs", **{name: name for name in sorted({run.job for run in period})}}
        if job:
            jobs.setdefault(job, job)
        schedules = {"": "Any", **{name: name for name in sorted({r.schedule for r in period})}}
        if schedule:
            schedules.setdefault(schedule, schedule)
        body = f"""<h1>{APP} logs</h1>
<form action="{self.root}">
<label>Period<select name="days">{_options(_PERIODS, days)}</select></label>
<label>Job<select name="job">{_options(jobs, job)}</select></label>
<label>Schedule<select name="schedule">{_options(schedules, schedule)}</select></label>
<label>Status<select name="status">{
    _options({"": "Any status", **{s: s for s in STATUSES}}, status)}</select></label>
<label>Output contains<input name="text" value="{escape(text)}"></label>
<button>Show</button> <a href="{self.root}">Reset</a></form>"""
        if not before:
            body += self._report([
                run for run in period
                if job in ("", run.job) and schedule in ("", run.schedule)
            ], days)
        body += f"<h2>Runs</h2>{self._runs(found[:_PAGE])}"
        if len(found) > _PAGE:
            older = self._link(days=days, job=job, schedule=schedule, status=status,
                               text=text, before=str(found[_PAGE - 1].id))
            body += f'<p><a href="{older}">Older runs</a></p>'
        body += f'<p class="dim">The logs are in {escape(str(logs_file()))}</p>'
        return _document(f"{APP} logs", body)

    def _report(self, runs: list[Run], days: str) -> str:
        if not runs:
            return ""
        rows = "".join(
            f'<tr><td class="job" title="{escape(item.job)}">'
            f'<a href="{self._link(days=days, job=item.job, schedule=item.schedule)}">'
            f"{escape(item.job)}</a></td><td>{escape(item.schedule)}</td>"
            f'<td class="num">{item.runs}</td><td class="num">{item.ok}</td>'
            f'<td class="num{" failed" * bool(item.failed)}">{item.failed}</td>'
            f'<td class="num">{item.cut_short}</td>'
            f'<td class="num">{duration(item.average)}</td>'
            f'<td class="num">{duration(item.longest)}</td>'
            f'<td><a href="{self.root}run/{item.last.id}">{item.last.id}</a>, '
            f"{item.last.started:%Y-%m-%d %H:%M}, {_status(item.last)}</td></tr>"
            for item in report(runs)
        )
        return (
            '<h2>Report by job</h2>'
            '<div class="wide"><table><tr><th>Job<th>Schedule<th class="num">Runs'
            '<th class="num">OK<th class="num">Failed<th class="num">Cut short'
            '<th class="num">Average<th class="num">Longest<th>Last run</tr>'
            f"{rows}</table></div>"
        )

    def _runs(self, runs: list[Run]) -> str:
        if not runs:
            return "<p>No runs match.</p>"
        rows = "".join(
            f'<tr><td class="num"><a href="{self.root}run/{run.id}">{run.id}</a></td>'
            f'<td><a href="{self.root}run/{run.id}">{run.started:%Y-%m-%d %H:%M:%S}</a></td>'
            f'<td class="job" title="{escape(run.job)}">{escape(run.job)}</td>'
            f'<td>{_status(run)}</td><td class="num">{duration(run.seconds)}</td>'
            f'<td class="num">{run.out_lines:,}</td>'
            f'<td class="num">{run.err_lines:,}</td></tr>'
            for run in runs
        )
        return (
            '<div class="wide"><table><tr><th class="num">Run<th>Started<th>Job<th>Status'
            '<th class="num">Took<th class="num">Output lines<th class="num">Error lines</tr>'
            f"{rows}</table></div>"
        )

    def _lines(self, lines: list[Line], gaps: bool) -> str:
        parts = []
        expected = lines[0].number
        for line in lines:
            if gaps and line.number > expected:
                parts.append(f"... {line.number - expected:,} lines left out ...\n")
            expected = line.number + 1
            parts.append(f'<span class="time">{line.time:%H:%M:%S}</span>  '
                         f'<span class="{line.stream}">{escape(line.text)}</span>\n')
        return "".join(parts)

    def run(self, run: Run, query: dict[str, str]) -> str:
        body = (
            f'<p><a href="{self.root}">All logs</a></p><h1>Run {run.id} of {escape(run.job)}</h1>'
            f"<p>Schedule: {escape(run.schedule)}</p>"
            f"<p>{_status(run)}, started {run.started:%Y-%m-%d %H:%M:%S}, "
            f"took {duration(run.seconds)}</p>"
        )
        if run.command and run.command != run.job:
            body += f"<p>Command: <code>{escape(run.command)}</code></p>"
        stream = query.get("stream", "")
        if stream not in ("out", "err"):
            stream = ""
        everything = query.get("all") == "1"
        page = f"{self.root}run/{run.id}"
        body += "<p>Show: " + " | ".join(
            f"<b>{title}</b>" if value == stream else f'<a href="{page}?stream={value}">{title}</a>'
            for value, title in (("", "Everything"), ("out", "Output (stdout)"),
                                 ("err", "Errors (stderr)"))
        ) + f' | <a href="{page}/text?stream={stream}">Plain text</a></p>'
        # One more than shown, to know whether there are more.
        lines = find_lines(run, stream=stream or None, last=None if everything else _SHOWN + 1)
        if not everything and len(lines) > _SHOWN:
            lines = lines[1:]
            body += (f'<p>Only the last {_SHOWN:,} lines are shown. '
                     f'<a href="{page}?stream={stream}&amp;all=1">Show all</a></p>')
        if lines:
            body += f"<pre>{self._lines(lines, gaps=not stream)}</pre>"
        else:
            body += '<p class="dim">Nothing was printed.</p>'
        return _document(f"Run {run.id} of {run.job}", body, refresh=run.status == "running")


def _plain(lines: list[Line]) -> str:
    return "".join(f"{line.text}\n" for line in lines)


def make_server(port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    """A server for the viewer and the address to open.

    The address holds a random key, because other users of this computer and
    web pages open in the browser can reach the port too.
    """
    root = f"/{secrets.token_urlsafe(16)}/"
    pages = _Pages(root)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            url = urlsplit(self.path)
            if not secrets.compare_digest(url.path[:len(root)].encode(), root.encode()):
                self._send(404, "Not found. Open the address that davecron printed.")
                return
            query = {k: v[-1] for k, v in parse_qs(url.query).items()}
            try:
                self._answer(url.path[len(root):], query)
            except (OSError, sqlite3.Error) as error:
                self._send(500, f"The logs can't be read: {error}")

        def _answer(self, path: str, query: dict[str, str]) -> None:
            if not path:
                self._send(200, pages.index(query), "html")
                return
            match = re.fullmatch(r"run/(\d{1,18})(/text)?", path)
            run = find_run(int(match[1])) if match else None
            if match is None or run is None:
                self._send(404, "Not found. Old runs are deleted after a while.")
            elif match[2]:
                stream = query.get("stream")
                self._send(200, _plain(find_lines(run, stream=stream)))
            else:
                self._send(200, pages.run(run, query), "html")

        def _send(self, code: int, text: str, kind: str = "plain") -> None:
            data = text.encode("utf-8", "replace")
            self.send_response(code)
            for name, value in (
                ("Content-Type", f"text/{kind}; charset=utf-8"),
                ("Content-Length", str(len(data))),
                ("Cache-Control", "no-store"),
                ("X-Content-Type-Options", "nosniff"),
                ("Referrer-Policy", "no-referrer"),
                ("Content-Security-Policy",
                 "default-src 'none'; style-src 'unsafe-inline'; form-action 'self';"
                 " frame-ancestors 'none'; base-uri 'none'"),
            ):
                self.send_header(name, value)
            self.end_headers()
            try:
                self.wfile.write(data)
            except ConnectionError:
                pass  # the browser moved on

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return server, f"http://127.0.0.1:{server.server_address[1]}{root}"

import pytest

from davecron import CronError, load_crontab, parse_crontab


def test_parse():
    entries = parse_crontab("""
# comment
A=1
*/5 * * * *   echo  "two  spaces"
A = "two words"
CRON_TZ=Europe/London
@daily backup --all x=y
@reboot hello
""")
    assert [e.schedule_text for e in entries] == ["*/5 * * * *", "@daily", "@reboot"]
    assert [e.command for e in entries] == ['echo  "two  spaces"', "backup --all x=y", "hello"]
    assert [e.env["A"] for e in entries] == ["1", "two words", "two words"]
    assert entries[0].timezone is None
    assert str(entries[1].timezone) == "Europe/London"
    assert entries[0].line == 4


def test_reports_every_error():
    with pytest.raises(CronError) as error:
        parse_crontab("* * * * *\n99 * * * * x\nCRON_TZ=Mars/Base\n@daily\n@oops x", "tab")
    lines = str(error.value).splitlines()
    assert [line.split(": ")[0] for line in lines] == [f"tab:{n}" for n in range(1, 6)]


def test_notepad_file(tmp_path):
    path = tmp_path / "crontab"
    path.write_bytes(b"\xef\xbb\xbf@hourly echo hi\r\n")
    assert load_crontab(path)[0].command == "echo hi"


def test_not_utf8(tmp_path):
    path = tmp_path / "crontab"
    path.write_bytes(b"@hourly echo \xe9\xff")
    with pytest.raises(CronError, match="UTF-8"):
        load_crontab(path)

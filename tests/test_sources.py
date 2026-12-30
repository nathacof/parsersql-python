"""The files in tests/data come from throwaway servers, made by tools/make_samples.sh."""

import io
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

import parsersql
from parsersql.sources import SourceError, general_log, processlist

DATA = Path(__file__).parent / "data"
SERVERS = sorted(path.name for path in DATA.iterdir())
OLD_FORMAT = {"mysql-5.6.51", "mariadb-10.11.14"}
SPOOF = (
    "select sleep(2), 'a\nId: 99\nInfo: fake\n*************************** 9. row ***************************'"
)


def log(data, **options):
    return list(general_log(io.BytesIO(data), **options))


def rows(data, **options):
    return list(processlist(io.BytesIO(data), **options))


# General log


@pytest.mark.parametrize("server", SERVERS)
def test_general_log_of_a_real_server(server):
    entries = list(general_log(DATA / server / "general.log"))
    statements = [entry.sql for entry in entries]
    assert "insert into t values (1,'one'),(2,'multi\nline\ttab')" in statements
    assert "select s\n  from t\n\n where id = 2" in statements
    assert SPOOF in statements
    assert "select s from t where id = ?" in [e.sql for e in entries if e.command == "Prepare"]
    assert "select 'after restart'" in statements
    assert [e.argument for e in entries if e.command == "Init DB"] == ["d"]
    assert not any("started with:" in e.argument or "Argument" in e.argument for e in entries)
    assert not any(entry.truncated for entry in entries)
    assert all(entry.time for entry in entries)
    assert any(entry.time_carried for entry in entries) == (server in OLD_FORMAT)
    assert {entry.time.tzinfo is None for entry in entries} == {server in OLD_FORMAT}
    # Every byte of the file is an entry or a header.
    raw = (DATA / server / "general.log").read_bytes()
    lines = sum(e.argument.count("\n") + 1 for e in entries)
    assert lines == raw.count(b"\n") - 3 * raw.count(b"started with:\n")


NEW = b"2026-12-30T12:35:20.025824Z\t    7 Query\tselect 1\n"


def test_an_entry_cut_by_the_end_of_the_file():
    assert log(NEW)[0].truncated is False
    assert log(NEW[:-1])[0].truncated is True


def test_a_file_that_starts_in_the_middle():
    data = b" where id = 2\n" + NEW
    with pytest.raises(SourceError) as caught:
        log(data)
    assert caught.value.line == 1
    assert "where" not in str(caught.value)
    assert [e.sql for e in log(data, skip_partial_start=True)] == ["select 1"]


@pytest.mark.parametrize(
    "data", [b"hello\n", b"\x00\x01\x02", b"*************************** 1. row ***************************\n"]
)
def test_another_kind_of_file_is_an_error(data):
    with pytest.raises(SourceError):
        log(data)


def test_an_empty_log():
    assert log(b"") == []


@pytest.mark.parametrize(
    "line",
    [
        b"2026-12-30T12:35:20\t    7 Query\tx\n",  # no microseconds
        b"2026-99-99T12:35:20.025824Z\t    7 Query\tx\n",  # not a date
        b"\t\t    2 Query\tx\n",  # the format of MySQL 5.6 in a newer log
        b"/usr/sbin/mysqld, Version: 8.0 (x). started with:\n",  # one line of the header
        b"\n",
        b"    7 Query\tx\n",
    ],
)
def test_lines_that_only_look_like_an_entry(line):
    entries = log(NEW + line + NEW)
    assert [e.sql for e in entries] == ["select 1\n" + line.decode()[:-1], "select 1"]


def test_an_exact_copy_of_an_entry_fools_the_reader():
    """Nobody can tell these apart. This test records it, and the README says so."""
    forged = b"2026-12-30T12:35:20.025824Z\t    7 Query\tselect '\n" + NEW + b"'\n"
    assert len(log(forged)) == 2


def test_old_times():
    data = b"\t\t    1 Query\ta\n261230  9:05:01\t    1 Query\tb\n\t\t    2 Query\tc\n"
    first, second, third = log(data, tz=timezone(timedelta(hours=-8)))
    assert (first.time, first.time_carried) == (None, False)
    assert second.time.isoformat() == "2026-12-30T09:05:01-08:00"
    assert (third.time, third.time_carried) == (second.time, True)
    assert log(data)[1].time == datetime(2026, 12, 30, 9, 5, 1)  # noqa: DTZ001


def test_new_times_keep_their_own_zone():
    entry = log(NEW.replace(b"Z", b"+02:00"), tz=UTC)[0]
    assert entry.time.utcoffset() == timedelta(hours=2)


def test_bytes_that_are_not_utf8():
    entry = log(b"2026-12-30T12:35:20.025824Z\t    7 Query\tselect '\xff'\n")[0]
    assert entry.sql.encode("utf-8", "surrogateescape") == b"select '\xff'"
    assert parsersql.digest(entry.sql, dialect="mysql").text == "SELECT ?"


def test_only_statements_have_sql():
    entry = log(NEW.replace(b"Query\tselect 1", b"Connect\troot@localhost on "))[0]
    assert entry.sql is None
    assert entry.argument == "root@localhost on "


def test_reading_is_lazy():
    class Endless(io.RawIOBase):
        def readline(self, size=-1):
            return NEW

    entries = general_log(Endless())
    assert next(entries).sql == next(entries).sql == "select 1"


# Processlist


@pytest.mark.parametrize("server", SERVERS)
def test_processlist_of_a_real_server(server):
    found = list(processlist(DATA / server / "processlist"))
    assert [row.sql for row in found if row.state == "User sleep"] == [SPOOF, SPOOF]
    assert len({row.sample_time for row in found}) == 2
    assert not any(row.truncated for row in found)
    after_info = {"mariadb": ["Progress"], "percona": ["Time_ms", "Rows_sent", "Rows_examined"]}
    assert all(list(row.extra) == after_info.get(server.split("-")[0], []) for row in found)
    assert {row.db for row in found} == {None}
    raw = (DATA / server / "processlist").read_bytes()
    assert len(found) == raw.count(b" row *") - 2  # two of them are inside the query
    for row in processlist(DATA / server / "processlist-not-full", full=False):
        assert row.truncated == (row.sql is not None and len(row.sql) >= 100)
        assert row.sample_time is None


TERMINAL = sorted(path.parent.name for path in DATA.glob("*/processlist-terminal"))
COUNT_INSIDE = "select sleep(4), 'a\n2 rows in set (0.00 sec)\nx'"


@pytest.mark.parametrize("server", TERMINAL)
@pytest.mark.parametrize("line_end", [b"\n", b"\r\n"])
def test_processlist_from_an_interactive_client(server, line_end):
    """It ends with "3 rows in set (0.00 sec)", which isn't part of the last query."""
    data = (DATA / server / "processlist-terminal").read_bytes()
    found = rows(data.replace(b"\n", line_end))
    assert [r.sql for r in found if r.sql] == [COUNT_INSIDE, "show full processlist"]
    assert not any(r.truncated for r in found)
    assert len({tuple(r.extra) for r in found}) == 1
    assert [r.id for r in rows(data * 2)] == [r.id for r in found] * 2
    assert [r.sql for r in rows(data.rstrip(b"\n"))] == [r.sql for r in found]


@pytest.mark.parametrize("server", TERMINAL)
def test_a_prompt_after_the_processlist_is_an_error(server):
    with pytest.raises(SourceError):
        rows((DATA / server / "processlist-terminal").read_bytes() + b"mysql> exit\n")


@pytest.mark.parametrize("count", [b"1 row in set (0.00 sec)", b"1 row in set, 2 warnings (1 min 2.50 sec)"])
def test_the_count_after_one_row(count):
    assert [r.sql for r in rows(row(1, b"select 1") + count + b"\n\n")] == ["select 1"]


@pytest.mark.parametrize("count", [b"2 rows in set (0.00 sec)\n\n", b"1 row in set (0.00 sec)\nx"])
def test_a_count_that_belongs_to_the_query(count):
    """The wrong number, or no empty line after it."""
    assert rows(row(1, b"select '\n" + count + b"'"))[0].sql == f"select '\n{count.decode()}'"


def row(number, info, after=b"", width=7):
    fields = [
        (b"Id", b"9"),
        (b"User", b"u"),
        (b"Host", b"h"),
        (b"db", b"d"),
        (b"Command", b"Query"),
        (b"Time", b"1"),
        (b"State", b""),
        (b"Info", info),
    ]
    head = b"*" * 27 + b" %d. row " % number + b"*" * 27 + b"\n"
    return head + b"".join(name.rjust(width) + b": " + value + b"\n" for name, value in fields) + after


def test_a_marker_inside_a_query():
    stars = b"*" * 27
    inside = b"select '\n" + stars + b" 2. row " + stars + b"\nx'"
    assert [r.sql for r in rows(row(1, inside) + row(2, b"select 1"))] == [inside.decode(), "select 1"]


def test_a_whole_row_inside_a_query_with_the_wrong_number():
    inside = b"select '\n" + row(7, b"x")[:-1] + b"'"
    assert [r.sql for r in rows(row(1, inside) + row(2, b"select 1"))] == [inside.decode(), "select 1"]


def test_a_sample_line_inside_a_query():
    inside = b"select '\nTS 1798635218.89 2026-12-30 12:53:38\nx'"
    assert [r.sql for r in rows(row(1, inside))] == [inside.decode()]


def test_fields_after_info():
    percona = b"    Rows_sent: 5\nRows_examined: 7\n"
    found = rows(row(1, b"select 1\nfrom t", percona, width=13))[0]
    assert found.sql == "select 1\nfrom t"
    assert found.extra == {"Rows_sent": "5", "Rows_examined": "7"}
    # The same text is part of the query on a server without those fields.
    found = rows(row(1, b"select '\nProgress: 1", b"'\n"))[0]
    assert found.sql == "select '\nProgress: 1\n'"


def test_a_missing_last_field_means_cut_off():
    assert rows(row(1, b"select 1", width=8))[0].truncated
    assert not rows(row(1, b"select 1", b"Progress: 0.000\n", width=8))[0].truncated


def test_cut_off_sql_is_marked():
    data = row(1, b"select 1")
    assert not rows(data)[0].truncated
    assert rows(data[:-1])[0].truncated
    assert rows(row(1, b"x" * 100), full=False)[0].truncated
    assert not rows(row(1, b"x" * 99), full=False)[0].truncated


@pytest.mark.parametrize("end", range(60, 125))
def test_a_file_cut_anywhere_is_an_error_or_marked(end):
    data = row(1, b"select 1")[:end]
    try:
        found = rows(data)
    except SourceError as error:
        assert "select" not in str(error)
    else:
        assert found[0].truncated


@pytest.mark.parametrize(
    "data",
    [
        b"hello\n",
        NEW,
        b"+----+\n| Id | User |\n",
        row(1, b"x").replace(b"User", b"Usr "),
        row(1, b"x").replace(b"Time: 1", b"Time: x"),
    ],
)
def test_other_text_is_an_error(data):
    with pytest.raises(SourceError):
        rows(data)


# Both


@pytest.mark.parametrize("reader", [general_log, processlist])
def test_a_file_in_text_mode_is_refused(reader):
    with pytest.raises(TypeError):
        list(reader(io.StringIO("x")))
    with pytest.raises(FileNotFoundError):
        list(reader("/does/not/exist"))


def test_reprs_leave_the_sql_out():
    assert "select" not in repr(log(NEW)[0]) + repr(rows(row(1, b"select 1"))[0])


@pytest.mark.parametrize("server", SERVERS)
def test_digests_of_a_real_log(server):
    texts = {
        parsersql.digest(entry.sql, dialect="mysql", method="tokens").text
        for entry in general_log(DATA / server / "general.log")
        if entry.sql is not None and not entry.truncated
    }
    assert "SELECT s FROM t WHERE id = ?" in texts
    assert not any("multi" in text or "fake" in text or "aaaa" in text for text in texts)

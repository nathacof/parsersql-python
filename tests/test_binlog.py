"""The logs in tests/data come from a throwaway source and replica, made by tools/make_binlog_samples.sh.

The expected values are the ones in tools/binlog*.sql, not what the reader said.
"""

import builtins
import io
import json
import struct
import sys
import zlib
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

import parsersql
from parsersql.sources import PartialJson, RowChange, SourceError, Statement, binlog
from parsersql.sources._binlog_values import Malformed, read_json

DATA = Path(__file__).parent / "data"
SERVERS = sorted(path.name for path in DATA.iterdir())
MYSQL_8 = [name for name in SERVERS if name >= "mysql-8" or name.startswith("percona")]
NAMED = ["mysql-8.0.46", "mysql-9.7.1"]  # made with binlog_row_metadata=FULL
TAGGED = ["mysql-8.4.8", "mysql-9.7.1"]
MARIADB = "mariadb-10.11.14"
SPOOF = "insert into st values (1, 'one'), (2, 'multi\nline\n/*!*/;\n# at 4\nDELIMITER ;')"


def records(server, kind="binlog"):
    return [r for path in sorted((DATA / server).glob(f"{kind}.0*")) for r in binlog(path)]


def statements(server, kind="binlog"):
    return [r for r in records(server, kind) if isinstance(r, Statement)]


def changes(server, table, kind="binlog"):
    return [r for r in records(server, kind) if isinstance(r, RowChange) and r.table == table]


def unsigned(change, row, number):
    """What an unsigned column holds. Old servers don't log that it is unsigned."""
    column, value = change.columns[number], row[number]
    if column.unsigned is None and value < 0:
        return value + (1 << {"tinyint": 8, "mediumint": 24, "int": 32, "bigint": 64}[column.type])
    return value


@pytest.fixture(autouse=True)
def zstd():
    if sys.version_info < (3, 14):
        pytest.importorskip("zstandard")


@pytest.mark.parametrize("server", SERVERS)
def test_statements(server):
    found = statements(server)
    direct = {s.sql: s for s in found if not s.row_based}
    assert direct[SPOOF].db == "d"
    assert direct[SPOOF].thread_id > 0
    assert direct["insert into st values (3, @u)"].server_id == 1
    assert direct["insert into st values (5, now(6))"].time == datetime(
        2023, 11, 14, 22, 13, 20, 123456, tzinfo=UTC
    )
    load = next(sql for sql in direct if sql.startswith(("load data", "LOAD DATA")))
    assert "load.txt' INTO TABLE" in load
    original = {s.sql: s for s in found if s.row_based}
    assert original["delete from v where id > 3"].thread_id is None
    assert all(s.time.tzinfo is UTC for s in found)


@pytest.mark.parametrize("server", SERVERS)
def test_the_sql_mode_decides_how_to_read_a_statement(server):
    found = {s.sql: s for s in statements(server)}
    odd = found["insert into \"st\" values (4, 'back\\')"]
    assert (odd.ansi_quotes, odd.backslash_escapes) == (True, False)
    assert (found[SPOOF].ansi_quotes, found[SPOOF].backslash_escapes) == (False, True)
    options = {"ansi_quotes": odd.ansi_quotes, "backslash_escapes": odd.backslash_escapes}
    assert parsersql.parse(odd.sql, dialect="mysql", **options).type == "INSERT"
    row_based = found["insert into st values (10,'ten')"]
    assert (row_based.sql_mode is None) == (server == MARIADB)


@pytest.mark.parametrize("server", SERVERS)
def test_every_type(server):
    first, few, zeros, update, delete, last = changes(server, "v")
    assert [c.action for c in (first, few, zeros, update, delete, last)] == [
        "insert", "insert", "insert", "update", "delete", "insert",
    ]  # fmt: skip
    ((before, row),) = first.rows
    assert before is None
    assert [unsigned(first, row, n) for n in (0, 2, 5, 8)] == [1, 255, 16777215, 18446744073709551615]
    assert [row[n] for n in (1, 3, 4, 6, 7)] == [-128, -32768, -8388608, -2147483648, -9223372036854775808]
    assert [row[n] for n in (9, 10)] == [1.5, -2.25]
    assert [str(row[n]) for n in (11, 12, 13)] == [
        "-12345678901234567890.0123456789", "-99999", "123456789.987654321",
    ]  # fmt: skip
    assert [row[n] for n in range(14, 25)] == [
        0b101010101010, 2024, "2024-02-29", "-838:59:59", "-00:00:00.500", "-10:11:12.000001",
        "2024-12-31 23:59:59", "2024-01-02 03:04:05.67", "1000-01-01 00:00:00.00001",
        "2024-01-02 03:04:05", "2024-01-02 03:04:05.000006",
    ]  # fmt: skip
    assert [row[n] for n in (25, 27, 28)] == [b"ab", b"x\ny", b"z" * 300]
    assert [row[n].rstrip(b"\0") for n in (29, 30, 31)] == [b"\0\xff", b"\1\2", b"tiny"]
    assert [row[n] for n in (32, 33, 34)] == [b"\0", 3, 0b101]
    assert first.sql.startswith("insert into v values (1,")

    assert [unsigned(few, after, 0) for _, after in few.rows] == [2, 4294967295]
    assert all(few.rows[0][1][n] is None for n in range(1, 35))
    zero = zeros.rows[0][1]
    assert [zero[n] for n in (11, 12, 15, 16, 17, 18, 19, 20)] == [
        Decimal("0.0000000001"), 7, 0, "0000-00-00", "00:00:00", "12:00:00.125", "838:59:58.999999",
        "0000-00-00 00:00:00",
    ]  # fmt: skip
    assert [(b[1], a[1], a[27]) for b, a in update.rows] == [(-128, 5, b"it's"), (None, 5, b"it's")]
    assert [(unsigned(delete, b, 0), a) for b, a in delete.rows] == [(4294967295, None)]


@pytest.mark.parametrize("server", SERVERS)
def test_a_change_without_its_statement(server):
    """Turning the option off for a session must not give a change the statement before it."""
    found = {row[1]: c for c in changes(server, "st") for _, row in c.rows if row and row[0] in (10, 30)}
    assert found[b"no statement"].sql is None
    assert found[b"ten"].sql == "insert into st values (10,'ten')"


@pytest.mark.parametrize("server", SERVERS)
def test_a_relay_log_has_what_the_source_logged(server):
    """The original statements don't reach MariaDB's relay log, as mariadb-binlog also shows."""
    lost = server == MARIADB

    def content(kind):
        return [
            (
                r.time,
                r.server_id,
                r.gtid,
                getattr(r, "rows", None),
                None if lost and hasattr(r, "rows") else r.sql,
            )
            for r in records(server, kind)
            if not (lost and getattr(r, "row_based", False))
        ]

    source, relay = content("binlog"), content("relay")
    assert len(relay) > 25
    assert relay == source[: len(relay)]
    if lost:
        assert not any(getattr(r, "row_based", False) for r in records(server, "relay"))


@pytest.mark.parametrize("server", SERVERS)
def test_gtid(server):
    found = {r.gtid for r in records(server)}
    if server == "mysql-5.6.51":
        assert found == {None}
    elif server == MARIADB:
        assert found == {f"0-1-{number}" for number in range(1, len(found) + 1)}
    else:
        plain = [g for g in found if g.count(":") == 1]
        assert {int(g.split(":")[1]) for g in plain} == set(range(1, len(plain) + 1))
        tagged = [g for g in found if g.count(":") == 2]
        assert [g.split(":")[1:] for g in tagged] == ([["tagged", "1"]] if server in TAGGED else [])


@pytest.mark.parametrize("server", SERVERS)
def test_names_and_signs(server):
    change = changes(server, "v")[0]
    names = [c.name for c in change.columns]
    assert names[:3] == (["id", "i1", "u1"] if server in NAMED else [None] * 3)
    signs = [c.unsigned for c in change.columns][:9]
    known = [True, False, True, False, False, True, False, False, True]
    assert signs == (known if server in MYSQL_8 else [None] * 9)
    assert [c.type for c in change.columns][-3:] == ["blob", "enum", "set"]


@pytest.mark.parametrize("server", MYSQL_8)
def test_json(server):
    rows = [row for c in changes(server, "j") if c.action == "insert" for _, row in c.rows]
    assert rows[0][1] == {
        "a": [1, -2, 3.5, "é", True, False, None, {}, []], "big": 18446744073709551615,
        "neg": -9223372036854775808, "i32": 100000,
    }  # fmt: skip
    assert rows[1][1] is None
    assert rows[2][1] == "scalar"
    assert rows[3][1] == {
        "d": "2024-01-02 03:04:05.000006", "dec": Decimal("1.10"), "t": "-10:00:00.000000",
        "dd": "2024-01-02", "b": b"\0\xff",
    }  # fmt: skip
    assert rows[4][1] == {"long": "x" * 300, "k": ["y" * 200, 1]}
    minimal, partial = [c for c in changes(server, "j") if c.action == "update"]
    assert minimal.rows == (({0: 1}, {2: 10}),)
    ((before, after),) = partial.rows
    assert before[1]["a"][0] == 1
    assert isinstance(after[1], PartialJson)
    assert "$.a[0]" not in repr(after[1])
    assert b"$.a[0]" in after[1].data


@pytest.mark.parametrize("server", MYSQL_8)
def test_a_compressed_transaction(server):
    found = [s for s in statements(server) if "compressed" in s.sql and s.row_based]
    assert [s.sql for s in found] == ["insert into st values (20,'compressed')"]
    begin = next(s for s in statements(server) if s.gtid == found[0].gtid)
    assert (begin.sql, begin.position) == ("BEGIN", found[0].position)


def test_vector():
    (change,) = changes("mysql-9.7.1", "ve")
    assert change.rows == ((None, {0: 1, 1: [1.0, 2.5, -3.0]}),)


def test_mariadb_compression():
    (change,) = changes(MARIADB, "mc")
    full, empty = (row for _, row in change.rows)
    assert full[1] == b"q" * 500
    assert full[2] == b"w" * 200
    assert (empty[1], empty[2]) == (b"", b"x")
    assert [c.type for c in change.columns][1:3] == ["blob", "varchar"]
    found = [s.sql for s in statements(MARIADB)]
    assert any(sql.startswith("insert into st values (21, '      ") for sql in found)
    assert any(row and row[1] == b"compressed " * 7 for c in changes(MARIADB, "st") for _, row in c.rows)


def test_nothing_secret_in_a_repr_or_a_digest():
    for server in SERVERS:
        for record in records(server):
            assert "hunter2" not in repr(record)
            if isinstance(record, RowChange):
                assert "rows" not in repr(record)
            elif not record.row_based:
                digest = parsersql.digest(
                    record.sql, dialect="mysql", method="tokens", backslash_escapes=record.backslash_escapes
                )
                assert "hunter2" not in digest.text
                assert "back" not in digest.text


# Damaged files. LOG is a small one that has every kind of event in it.

LOG = (DATA / "mysql-5.7.44" / "binlog.000001").read_bytes()


def test_other_files():
    for data, message in [
        (b"", "isn't a binary log"),
        (b"\xfd\x62\x69\x6e" + b"x" * 600, "encrypted"),
        (b"2026-12-30T12:35:20.025824Z\t    7 Query\tselect 1\n", "isn't a binary log"),
    ]:
        with pytest.raises(SourceError, match=message) as caught:
            list(binlog(io.BytesIO(data)))
        assert (caught.value.position, caught.value.line) == (0, None)
    with pytest.raises(TypeError):
        next(binlog(io.StringIO("x")))
    assert list(binlog(io.BytesIO(LOG[:4]))) == []  # the server has only just made the file


def test_a_file_that_was_cut_anywhere():
    whole = list(binlog(io.BytesIO(LOG)))
    ends = {4}
    while (end := max(ends)) < len(LOG):
        ends.add(end + int.from_bytes(LOG[end + 9 : end + 13], "little"))
    for size in range(4, len(LOG), 7):
        found = []
        try:
            found.extend(binlog(io.BytesIO(LOG[:size])))
            assert size in ends
        except SourceError as error:
            assert size not in ends
            assert error.position == max(end for end in ends if end < size)
        assert found == whole[: len(found)]


def test_a_changed_byte_is_noticed():
    for at in range(4, len(LOG), 13):
        if at == 4 + 17:  # the flag that says the file is open, which has no checksum
            continue
        data = LOG[:at] + bytes([LOG[at] ^ 0x10]) + LOG[at + 1 :]
        with pytest.raises(SourceError):
            list(binlog(io.BytesIO(data)))


def test_a_log_that_is_still_open():
    data = bytearray(LOG)
    data[4 + 17] |= 1
    assert list(binlog(io.BytesIO(bytes(data)))) == list(binlog(io.BytesIO(LOG)))


def event(kind, body, flags=0):
    head = struct.pack("<IBIIIH", 1700000000, kind, 1, 19 + len(body) + 4, 0, flags)
    return head + body + struct.pack("<I", zlib.crc32(head + body))


FORMAT = LOG[4 : 4 + int.from_bytes(LOG[13:17], "little")]


@pytest.mark.parametrize(
    ("kind", "body", "message"),
    [
        (26, b"\1\0\0", "lost events"),
        (99, b"", "type 99 is not supported"),
        (164, b"", "encrypted"),
        (30, b"\7\0\0\0\0\0\1\0\2\0\1\1\0", "wasn't described"),
        (40, b"\1\1\5\2\1\7\0" + b"xxxxx", "unknown method"),
        (40, b"\2\1\0\3\1\5\0" + b"not zstd", "damaged"),
        (2, b"\1\0\0\0" * 2, "past the end"),
    ],
)
def test_events_that_stop_the_reader(kind, body, message):
    with pytest.raises(SourceError, match=message) as caught:
        list(binlog(io.BytesIO(b"\xfebin" + FORMAT + event(kind, body))))
    assert caught.value.position == 4 + len(FORMAT)


def test_an_unknown_event_that_the_server_calls_ignorable():
    assert list(binlog(io.BytesIO(b"\xfebin" + FORMAT + event(99, b"", flags=0x80)))) == []


def test_an_event_before_the_format():
    with pytest.raises(SourceError, match="doesn't start with its format"):
        list(binlog(io.BytesIO(b"\xfebin" + event(3, b""))))


def test_without_zstandard(monkeypatch):
    real = builtins.__import__

    def no_zstd(name, *args, **options):
        if name in ("zstandard", "compression"):
            raise ImportError(name)
        return real(name, *args, **options)

    monkeypatch.setattr(builtins, "__import__", no_zstd)
    with pytest.raises(SourceError, match="Install zstandard"):
        records("mysql-8.0.46")


def wide_object(key, value):
    """A JSON object with 4-byte offsets, as MySQL writes one of more than 64 KB."""
    text = value.encode()
    size = len(text)
    length = b""
    while size > 127:
        length += bytes([size & 127 | 128])
        size >>= 7
    length += bytes([size])
    start = 8 + 6 + 5
    total = start + len(key) + len(length) + len(text)
    return (
        b"\1" + struct.pack("<II", 1, total) + struct.pack("<IH", start, len(key))
        + b"\x0c" + struct.pack("<I", start + len(key)) + key.encode() + length + text
    )  # fmt: skip


def test_wide_json():
    assert read_json(wide_object("k", "x" * 70000)) == {"k": "x" * 70000}
    assert read_json(b"") is None
    assert json.dumps(read_json(b"\4\1")) == "true"


@pytest.mark.parametrize(
    "data",
    [
        b"\x63",
        b"\4\7",
        b"\5\1",
        b"\2\1\0\xff\0",
        b"\x0c" + b"\xff" * 6,
        # An array whose items are all the same array, 60 levels deep. It would never end.
        b"\2" + struct.pack("<HH", 2, 10) + (b"\2" + struct.pack("<H", 0)) * 2,
        wide_object("k", "x" * 70000)[:-1],
    ],
)
def test_damaged_json(data):
    with pytest.raises(Malformed):
        read_json(data)

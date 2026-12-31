"""Every event of the logs in tests/data, and of small ones made here. See test_binlog.py for where the data comes from."""

import io
import struct
import zlib
from datetime import UTC, datetime

import pytest
from test_binlog import DATA, FORMAT, LOG, MARIADB, SERVERS, TAGGED, event, zstd  # noqa: F401

from parsersql.sources import (
    BinlogEvent,
    LogFormat,
    Rotate,
    RowChange,
    SourceError,
    Statement,
    binlog,
    binlog_events,
)

LOGS = sorted(DATA.glob("*/*.0*"))
STARTS = {"GTID", "ANONYMOUS_GTID", "GTID_TAGGED"}
IDS = [f"{path.parent.name}/{path.name}" for path in LOGS]


def small(*events):
    return b"\xfebin" + FORMAT + b"".join(events)


def read(data, **options):
    return list(binlog_events(io.BytesIO(data), **options))


@pytest.mark.parametrize("path", LOGS, ids=IDS)
def test_the_records_are_those_of_binlog(path):
    kept = [e.record for e in binlog_events(path) if isinstance(e.record, (Statement, RowChange))]
    assert kept == list(binlog(path))


@pytest.mark.parametrize("path", LOGS, ids=IDS)
def test_the_events_fill_the_file(path):
    data, at = path.read_bytes(), 4
    for e in binlog_events(path):
        if e.compressed:
            assert e.position < at
            continue
        assert e.position == at
        assert e.type_code == data[at + 4]
        assert e.size == int.from_bytes(data[at + 9 : at + 13], "little")
        assert e.end_position == int.from_bytes(data[at + 13 : at + 17], "little")
        assert data[at + 19 :].startswith(e.body)
        assert e.size - 19 - len(e.body) in (0, 4)
        at += e.size
    assert at == len(data)


@pytest.mark.parametrize("server", SERVERS)
def test_names(server):
    names = {e.type for path in (DATA / server).glob("*.0*") for e in binlog_events(path)}
    assert {"FORMAT_DESCRIPTION", "QUERY", "TABLE_MAP", "XID", "ROTATE", "STOP"} <= names
    assert not any(name.startswith("UNKNOWN") or name.endswith("_EVENT") for name in names)
    assert names & ({"WRITE_ROWS", "WRITE_ROWS_V1"})
    assert ("ANNOTATE_ROWS" if server == MARIADB else "ROWS_QUERY") in names
    assert ("GTID_TAGGED" in names) == (server in TAGGED)


@pytest.mark.parametrize("server", SERVERS)
def test_the_format_and_the_next_file(server):
    events = list(binlog_events(DATA / server / "binlog.000001"))
    first, last = events[0], events[-1]
    assert isinstance(first.record, LogFormat)
    assert server.split("-")[1] in first.record.server_version
    assert first.record.checksums == (server != "percona-8.0.45")  # that log was made without
    assert last.type in ("ROTATE", "STOP")
    rotates = [e.record for e in events if e.type == "ROTATE"]
    assert rotates == [Rotate("bin.000002", 4)] * len(rotates)
    assert first.gtid is None and last.gtid is None


def test_a_relay_log_keeps_the_positions_of_the_source():
    events = [e for path in sorted((DATA / "mysql-8.4.8").glob("relay.0*")) for e in binlog_events(path)]
    source = {
        (e.end_position, e.type)
        for path in (DATA / "mysql-8.4.8").glob("binlog.0*")
        for e in binlog_events(path)
        if e.gtid and not e.compressed
    }
    copied = [e for e in events if e.gtid and not e.compressed]
    assert copied and any(e.end_position != e.position + e.size for e in copied)
    assert {(e.end_position, e.type) for e in copied} <= source


def test_a_compressed_transaction():
    events = [e for path in (DATA / "mysql-8.4.8").glob("binlog.0*") for e in binlog_events(path)]
    outside = [number for number, e in enumerate(events) if e.type == "TRANSACTION_PAYLOAD"]
    assert outside
    for number in outside:
        payload = events[number]
        inside = []
        for e in events[number + 1 :]:
            if not e.compressed:
                break
            inside.append(e)
        assert payload.record is None and not payload.compressed
        assert inside[0].type == "QUERY" and inside[0].record.sql == "BEGIN"
        assert inside[-1].type == "XID"
        assert {(e.position, e.gtid) for e in inside} == {(payload.position, payload.gtid)}
        assert all(e.size == 19 + len(e.body) for e in inside)


# Where to start


@pytest.mark.parametrize("path", LOGS, ids=IDS)
def test_start_at_every_transaction(path):
    events = list(binlog_events(path))
    for number, e in enumerate(events):
        if e.type in STARTS:
            assert list(binlog_events(path, start=e.position)) == events[number:]


def test_start_after_a_second_format():
    """A relay log can start without checksums and go on with them."""
    body = bytearray(FORMAT[19:-4])
    body[-1] = 0
    plain = event(15, bytes(body))
    unchecked = event(3, b"")[:-4]
    unchecked = unchecked[:9] + struct.pack("<I", 19) + unchecked[13:]
    data = b"\xfebin" + plain + unchecked + FORMAT + event(16, b"\1" + bytes(7)) + event(3, b"")
    events = read(data)
    assert [e.type for e in events] == ["FORMAT_DESCRIPTION", "STOP", "FORMAT_DESCRIPTION", "XID", "STOP"]
    assert [e.record.checksums for e in events if e.type == "FORMAT_DESCRIPTION"] == [False, True]
    for number, e in enumerate(events):
        assert read(data, start=e.position) == events[number:]


def test_start_at_the_end_waits_for_more():
    assert read(LOG, start=len(LOG)) == []


@pytest.mark.parametrize("start", [-1, 0, 3, 5, 4 + len(FORMAT) + 1, len(LOG) - 1, len(LOG) + 1, 1 << 40])
def test_start_where_no_event_starts(start):
    with pytest.raises(SourceError, match="no event starts") as caught:
        read(LOG, start=start)
    assert caught.value.position == start


def test_start_after_the_table_was_described():
    rows = next(e for e in read(LOG) if isinstance(e.record, RowChange))
    with pytest.raises(SourceError, match="wasn't described") as caught:
        read(LOG, start=rows.position)
    assert caught.value.position == rows.position


def test_start_needs_a_file_that_can_seek():
    class Pipe(io.BytesIO):
        def seekable(self):
            return False

    assert len(list(binlog_events(Pipe(LOG)))) == len(read(LOG))
    with pytest.raises(TypeError, match="seek"):
        list(binlog_events(Pipe(LOG), start=4))


# Events that binlog() stops at


def test_an_unknown_event():
    first, unknown, stop = read(small(event(99, b"new"), event(3, b"")))
    assert (unknown.type, unknown.type_code, unknown.body, unknown.record) == ("UNKNOWN_99", 99, b"new", None)
    assert unknown.position == first.position + first.size
    assert stop.type == "STOP"


def test_the_server_lost_events():
    _, incident = read(small(event(26, b"\1\0\0")))
    assert (incident.type, incident.record) == ("INCIDENT", None)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "isn't a binary log"),
        (b"\xfdbin" + bytes(600), "encrypted"),
        (small(event(164, b"")), "encrypted"),
        (small(event(2, b"\1\0\0\0" * 2)), "past the end"),
        (small(event(4, b"\4\0\0")), "past the end"),
        (small(event(3, b""))[:-1], "in the middle"),
        (small(event(3, b""))[:-1] + b"x", "checksum is wrong"),
        (b"\xfebin" + event(3, b""), "doesn't start with its format"),
    ],
)
def test_damage_still_stops_it(data, message):
    with pytest.raises(SourceError, match=message):
        read(data)


def test_a_file_that_was_cut_anywhere():
    whole = read(LOG)
    ends = {4} | {e.position + e.size for e in whole}
    for size in range(4, len(LOG), 7):
        found = []
        try:
            found.extend(binlog_events(io.BytesIO(LOG[:size])))
            assert size in ends
        except SourceError as error:
            assert size not in ends
            assert error.position == max(end for end in ends if end < size)
        assert found == [e for e in whole if e.position + e.size <= size]


def test_an_event_without_a_time():
    head = struct.pack("<IBIIIH", 0, 3, 1, 23, 0, 0x20)
    _, stop = read(small(head + struct.pack("<I", zlib.crc32(head))))
    assert (stop.time, stop.flags, stop.server_id, stop.end_position) == (None, 0x20, 1, 0)
    assert read(small(event(3, b"")))[1].time == datetime.fromtimestamp(1700000000, UTC)


def test_nothing_secret_in_a_repr():
    seen = False
    for path in LOGS:
        for e in binlog_events(path):
            seen |= b"hunter2" in e.body
            assert "hunter2" not in repr(e) and "body" not in repr(e)
    assert seen


def test_it_cannot_be_changed():
    e = read(LOG)[0]
    assert isinstance(e, BinlogEvent)
    with pytest.raises(AttributeError):
        e.type = "x"


def test_text_files():
    with pytest.raises(TypeError):
        next(binlog_events(io.StringIO("x")))

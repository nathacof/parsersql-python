from __future__ import annotations

import io
import os
import re
import uuid
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, BinaryIO

from ._binlog_values import (
    JSON,
    NUMERIC,
    YEAR,
    Malformed,
    PartialJson,
    Reader,
    read_meta,
    read_value,
    type_name,
    uncompress,
)
from ._files import SourceError, text

_MAGIC = b"\xfebin"
_ENCRYPTED = b"\xfdbin"
_HEADER = 19
_IGNORABLE = 0x80

_QUERY, _STOP, _ROTATE, _FORMAT, _EXECUTE_LOAD = 2, 3, 4, 15, 18
_TABLE_MAP, _INCIDENT, _ROWS_QUERY, _PAYLOAD = 19, 26, 29, 40
_GTID, _ANONYMOUS_GTID, _TAGGED_GTID = 33, 34, 42
_ANNOTATE_ROWS, _MARIADB_GTID, _MARIADB_ENCRYPTION, _QUERY_COMPRESSED = 160, 162, 164, 165
# type: (action, version of the format, is it compressed)
_ROWS = {
    23: ("insert", 1, False), 24: ("update", 1, False), 25: ("delete", 1, False),
    30: ("insert", 2, False), 31: ("update", 2, False), 32: ("delete", 2, False), 39: ("update", 2, False),
    166: ("insert", 1, True), 167: ("update", 1, True), 168: ("delete", 1, True),
    169: ("insert", 2, True), 170: ("update", 2, True), 171: ("delete", 2, True),
}  # fmt: skip
_PARTIAL_UPDATE = 39
# Events without a statement or a row change. The first line is about variables, files and row marks of
# statement-based logging: 5 INSERT_ID, 13 RAND, 14 @variable, and 9, 11, 17 the data of LOAD DATA.
_NOTHING_TO_READ = frozenset({5, 9, 11, 13, 14, 17})
_NOTHING_TO_READ |= {_STOP, _ROTATE, 16, 27, 28, 35, 36, 37, 38, 41}
_NOTHING_TO_READ |= {161, 163}

_ANSI_QUOTES, _NO_BACKSLASH_ESCAPES = 1 << 2, 1 << 20


@dataclass(frozen=True, slots=True)
class Statement:
    """One SQL statement. Its repr leaves the SQL out, because it can hold values."""

    time: datetime
    server_id: int
    position: int  # in this file, in bytes
    gtid: str | None
    thread_id: int | None  # None when row_based, because the log doesn't say
    db: str | None  # the default database. None when row_based
    sql: str = field(repr=False)
    row_based: bool  # True when the change itself follows, as RowChange records
    # When row_based, the mode at the start of the transaction. MariaDB doesn't log that, so there it is None.
    sql_mode: int | None

    @property
    def ansi_quotes(self) -> bool:
        """Pass it to ``parse`` and ``digest``."""
        return bool((self.sql_mode or 0) & _ANSI_QUOTES)

    @property
    def backslash_escapes(self) -> bool:
        """Pass it to ``parse`` and ``digest``."""
        return not (self.sql_mode or 0) & _NO_BACKSLASH_ESCAPES


@dataclass(frozen=True, slots=True)
class Column:
    type: str  # text and blob columns both say "blob", because the log makes no difference
    name: str | None  # only with binlog_row_metadata=FULL
    unsigned: bool | None  # None when the log doesn't say, or the column isn't a number


@dataclass(frozen=True, slots=True)
class RowChange:
    """Rows that one event changed. Its repr leaves the values out."""

    time: datetime
    server_id: int
    position: int
    gtid: str | None
    db: str
    table: str
    action: str  # insert, update or delete
    columns: tuple[Column, ...]
    # Each row is (before, after), and None where there is no such side. The keys are column numbers from 0.
    # A column that the log left out isn't in the dict.
    rows: tuple[tuple[dict[int, Any] | None, dict[int, Any] | None], ...] = field(repr=False)
    sql: str | None = field(repr=False)  # the original statement, if the server logged it


@dataclass(slots=True)
class _Table:
    db: str
    name: str
    types: list[tuple[int, bytes]]
    columns: tuple[Column, ...]


@dataclass(slots=True)
class _Event:
    kind: int
    seconds: int
    server_id: int
    flags: int
    position: int
    body: bytes


class _Binlog:
    def __init__(self, file: BinaryIO) -> None:
        self._file = file
        self._checksums = False
        self._post_headers = b""
        self._tables: dict[int, _Table] = {}
        self._gtid: str | None = None
        self._sql: str | None = None  # the original statement of the row changes that follow
        self._sql_mode: int | None = None

    def read(self) -> Iterator[Statement | RowChange]:
        magic = self._file.read(4)
        if magic == _ENCRYPTED:
            raise SourceError("this log is encrypted, and only the server can read it", position=0)
        if magic != _MAGIC:
            raise SourceError("this isn't a binary log", position=0)
        position = 4
        while header := self._file.read(_HEADER):
            try:
                event, size = self._event(header, position)
                yield from self._records(event)
            except Malformed as error:
                raise SourceError(str(error), position=position) from None
            position += size

    def _event(self, header: bytes, position: int) -> tuple[_Event, int]:
        if len(header) < _HEADER:
            raise Malformed("the file ends in the middle of an event")
        fields = Reader(header)
        seconds, kind, server_id = fields.uint(4), fields.uint(1), fields.uint(4)
        size, _, flags = fields.uint(4), fields.uint(4), fields.uint(2)
        if size < _HEADER:
            raise Malformed("an event has a size that isn't possible")
        body = self._file.read(size - _HEADER)
        if len(body) < size - _HEADER:
            raise Malformed("the file ends in the middle of an event")
        if kind == _FORMAT:
            checked = self._format(body)
            # The server sets this flag while it writes the file, and leaves the checksum as it was.
            header = header[:17] + bytes([header[17] & 0xFE]) + header[18:]
        elif not self._post_headers:
            raise Malformed("the log doesn't start with its format")
        else:
            checked = self._checksums
        if checked:
            if len(body) < 4:
                raise Malformed("an event is too short for its checksum")
            body, checksum = body[:-4], body[-4:]
            if zlib.crc32(body, zlib.crc32(header)) != int.from_bytes(checksum, "little"):
                raise Malformed("an event is damaged: its checksum is wrong")
        return _Event(kind, seconds, server_id, flags, position, body), size

    def _format(self, body: bytes) -> bool:
        """Read the event that describes the others. Returns whether it has a checksum itself."""
        reader = Reader(body)
        version = reader.uint(2)
        server = reader.take(50)
        reader.take(4)
        if version != 4 or reader.uint(1) != _HEADER:
            raise Malformed("this log is from a server older than MySQL 5.0")
        numbers = re.match(rb"(\d+)\.(\d+)\.(\d+)", server)
        release = tuple(map(int, numbers.groups())) if numbers else (0, 0, 0)
        # MySQL has checksums since 5.6.1, and MariaDB since 5.3.
        has_byte = release >= ((5, 3, 0) if b"MariaDB" in server else (5, 6, 1))
        self._post_headers = body[reader.at : len(body) - (5 if has_byte else 0)]
        method = body[-5] if has_byte and len(body) >= 5 else 0
        if method > 1:
            raise Malformed("this log uses an unknown kind of checksum")
        self._checksums = method == 1
        self._tables.clear()
        return has_byte

    def _records(self, event: _Event) -> Iterator[Statement | RowChange]:
        kind, reader = event.kind, Reader(event.body)
        if kind in _ROWS:
            yield self._row_change(event, reader)
        elif kind == _TABLE_MAP:
            self._table_map(reader)
        elif kind in (_QUERY, _QUERY_COMPRESSED, _EXECUTE_LOAD):
            yield self._query(event, reader)
        elif kind in (_ROWS_QUERY, _ANNOTATE_ROWS):
            if kind == _ROWS_QUERY:
                reader.take(1)  # a length, but only of the first 255 bytes
            self._sql = text(reader.take(reader.left))
            yield Statement(
                _time(event.seconds), event.server_id, event.position, self._gtid,
                None, None, self._sql, True, self._sql_mode,
            )  # fmt: skip
        elif kind in (_GTID, _ANONYMOUS_GTID, _TAGGED_GTID, _MARIADB_GTID):
            self._gtid = _read_gtid(event, reader)
            self._sql = self._sql_mode = None
        elif kind == _PAYLOAD:
            yield from self._payload(event, reader)
        elif kind == _MARIADB_ENCRYPTION:
            raise Malformed("the rest of this log is encrypted, and only the server can read it")
        elif kind == _INCIDENT:
            raise Malformed("the server noted here that it lost events, so this log isn't complete")
        elif kind != _FORMAT and kind not in _NOTHING_TO_READ and not event.flags & _IGNORABLE:
            raise Malformed(f"event type {kind} is not supported")

    def _post_header(self, kind: int, reader: Reader) -> Reader:
        size = self._post_headers[kind - 1] if kind <= len(self._post_headers) else 0
        return Reader(reader.take(size))

    def _query(self, event: _Event, reader: Reader) -> Statement:
        post = self._post_header(event.kind, reader)
        thread_id = post.uint(4)
        post.take(4)
        db_size = post.uint(1)
        post.take(2)
        status = Reader(reader.take(post.uint(2)))
        db = text(reader.take(db_size))
        reader.take(1)
        sql = reader.take(reader.left)
        if event.kind == _QUERY_COMPRESSED:
            sql = _mariadb_uncompress(sql)
        mode, micros = _read_status(status)
        if sql == b"BEGIN":
            self._sql_mode = mode
        self._sql = None
        return Statement(
            _time(event.seconds, micros), event.server_id, event.position, self._gtid,
            thread_id, db or None, text(sql), False, mode,
        )  # fmt: skip

    def _payload(self, event: _Event, reader: Reader) -> Iterator[Statement | RowChange]:
        """A transaction that MySQL compressed: whole events, without their checksums."""
        size, method = None, 0
        while kind := reader.packed():
            value = Reader(reader.take(reader.packed()))
            if kind == 2:
                method = value.packed()
            elif kind == 3:
                size = value.packed()
        data = reader.take(reader.left)
        if method == 0:
            data = _zstd(data, size)
        elif method != 255:
            raise Malformed("a transaction is compressed with an unknown method")
        inner = Reader(data)
        while inner.left:
            header = Reader(inner.take(_HEADER))
            seconds, kind, server_id = header.uint(4), header.uint(1), header.uint(4)
            length, _, flags = header.uint(4), header.uint(4), header.uint(2)
            if kind in (_PAYLOAD, _FORMAT):
                raise Malformed("a compressed transaction holds an event that can't be there")
            yield from self._records(
                _Event(kind, seconds, server_id, flags, event.position, inner.take(length - _HEADER))
            )

    def _table_map(self, reader: Reader) -> None:
        post = self._post_header(_TABLE_MAP, reader)
        table_id = post.uint(4 if post.end == 6 else 6)
        names = []
        for _ in range(2):
            names.append(text(reader.take(reader.uint(1))))
            reader.take(1)
        kinds = reader.take(reader.packed())
        meta = Reader(reader.take(reader.packed()))
        types = [read_meta(kind, meta) for kind in kinds]
        reader.take((len(kinds) + 7) // 8)  # which columns can be NULL
        self._tables[table_id] = _Table(names[0], names[1], types, _read_columns(types, reader))

    def _row_change(self, event: _Event, reader: Reader) -> RowChange:
        action, version, compressed = _ROWS[event.kind]
        post = self._post_header(event.kind, reader)
        table = self._tables.get(post.uint(4 if post.end == 6 else 6))
        if table is None:
            raise Malformed("a row change is for a table that wasn't described")
        ends_statement = post.uint(2) & 1
        if version == 2:
            reader.take(post.uint(2) - 2)
        count = reader.packed()
        if count != len(table.types):
            raise Malformed("a row change doesn't have as many columns as its table")
        present = [_bits(reader, count) for _ in range(2 if action == "update" else 1)]
        if compressed:
            reader = Reader(_mariadb_uncompress(reader.take(reader.left)))
        rows: list[tuple[dict[int, Any] | None, dict[int, Any] | None]] = []
        while reader.left:
            start = reader.at
            if action == "update":
                before = _read_row(table, present[0], reader)
                rows.append((before, _read_row(table, present[1], reader, event.kind == _PARTIAL_UPDATE)))
            else:
                row = _read_row(table, present[0], reader)
                rows.append((None, row) if action == "insert" else (row, None))
            if reader.at == start:
                raise Malformed("a row change has rows without columns")
        change = RowChange(
            _time(event.seconds), event.server_id, event.position, self._gtid, table.db, table.name,
            action, table.columns, tuple(rows), self._sql,
        )  # fmt: skip
        if ends_statement:  # the next change may come without its statement
            self._sql = None
        return change


def _time(seconds: int, micros: int = 0) -> datetime:
    return datetime.fromtimestamp(seconds, UTC) + timedelta(microseconds=micros)


def _bits(reader: Reader, count: int) -> list[int]:
    """The numbers of the bits that are set."""
    bits = int.from_bytes(reader.take((count + 7) // 8), "little")
    return [number for number in range(count) if bits >> number & 1]


def _read_row(table: _Table, present: list[int], reader: Reader, partial: bool = False) -> dict[int, Any]:
    partly: set[int] = set()
    if partial and reader.packed() & 1:
        documents = [number for number, (kind, _) in enumerate(table.types) if kind == JSON]
        partly = {documents[bit] for bit in _bits(reader, len(documents))}
    nulls = set(_bits(reader, len(present)))
    row: dict[int, Any] = {}
    for bit, number in enumerate(present):
        kind, meta = table.types[number]
        if bit in nulls:
            row[number] = None
        elif number in partly:
            row[number] = PartialJson(reader.take(reader.uint(meta[0])))
        else:
            row[number] = read_value(kind, meta, table.columns[number].unsigned, reader)
    return row


def _read_columns(types: list[tuple[int, bytes]], reader: Reader) -> tuple[Column, ...]:
    signs: list[bool] | None = None
    names: list[str] | None = None
    # The bits for signs are only about numbers. MySQL counts YEAR as one, and MariaDB too.
    numbers = [number for number, (kind, _) in enumerate(types) if kind in NUMERIC or kind == YEAR]
    while reader.left:
        kind = reader.uint(1)
        value = Reader(reader.take(reader.packed()))
        if kind == 1:
            bits = int.from_bytes(value.data, "big")
            top = 8 * len(value.data) - 1
            if len(numbers) > top + 1:
                raise Malformed("a table has too few signs for its columns")
            signs = [bool(bits >> (top - at) & 1) for at in range(len(numbers))]
        elif kind == 4:
            names = []
            while value.left:
                names.append(text(value.take(value.packed())))
            if len(names) != len(types):
                raise Malformed("a table has a different number of names and columns")
    unsigned: dict[int, bool] = dict(zip(numbers, signs, strict=True)) if signs is not None else {}
    return tuple(
        Column(
            type_name(kind), names[number] if names else None, unsigned.get(number) if kind != YEAR else None
        )
        for number, (kind, _) in enumerate(types)
    )


def _read_status(reader: Reader) -> tuple[int | None, int]:
    """The SQL mode and the microseconds, from the settings that a Query event carries."""
    mode, micros = None, 0
    fixed = {0: 4, 3: 4, 4: 6, 7: 2, 8: 2, 9: 8, 10: 4, 16: 1, 17: 8, 18: 2, 19: 1, 20: 1, 129: 8}
    while reader.left:
        code = reader.uint(1)
        if code == 1:
            mode = reader.uint(8)
        elif code in (13, 128):  # MariaDB has a number of its own for it
            micros = reader.uint(3)
        elif code in fixed:
            reader.take(fixed[code])
        elif code == 2:
            reader.take(reader.uint(1) + 1)
        elif code in (5, 6):
            reader.take(reader.uint(1))
        elif code == 11:
            reader.take(reader.uint(1))
            reader.take(reader.uint(1))
        elif code == 12:
            count = reader.uint(1)
            for _ in range(count if count != 254 else 0):
                while reader.uint(1):
                    pass
        else:
            break  # MySQL writes them in this order, and a later version may add more at the end
    return mode, micros


def _read_gtid(event: _Event, reader: Reader) -> str | None:
    if event.kind == _ANONYMOUS_GTID:
        return None
    if event.kind == _MARIADB_GTID:
        number, domain = reader.uint(8), reader.uint(4)
        return f"{domain}-{event.server_id}-{number}"
    if event.kind == _GTID:
        reader.take(1)
        source = uuid.UUID(bytes=reader.take(16))
        return f"{source}:{reader.int(8)}"
    return _tagged_gtid(reader)


def _variable(reader: Reader) -> int:
    """An integer of mysql::serialization. The number of low bits that are 1 says how many bytes follow."""
    first = reader.uint(1)
    more = 0
    while more < 8 and first >> more & 1:
        more += 1
    rest = reader.uint(more)
    return rest if more == 8 else first >> (more + 1) | rest << (7 - more)


def _tagged_gtid(reader: Reader) -> str:
    """MySQL 8.3 and later, only for a GTID with a tag. Each field has its number in front."""
    for _ in range(3):  # version, size and the last field that can't be skipped
        _variable(reader)
    if _variable(reader) != 0:
        raise Malformed("a tagged GTID is not valid")
    _variable(reader)
    if _variable(reader) != 1:
        raise Malformed("a tagged GTID is not valid")
    source = [_variable(reader) for _ in range(16)]
    if max(source) > 255 or _variable(reader) != 2:
        raise Malformed("a tagged GTID is not valid")
    number = _variable(reader)
    number = -(number >> 1) - 1 if number & 1 else number >> 1
    if _variable(reader) != 3:
        raise Malformed("a tagged GTID is not valid")
    tag = text(reader.take(_variable(reader)))
    return f"{uuid.UUID(bytes=bytes(source))}:{tag}:{number}"


def _mariadb_uncompress(data: bytes) -> bytes:
    reader = Reader(data)
    head = reader.uint(1)
    if head & 0xF0 != 0x80:
        raise Malformed("an event is compressed with an unknown method")
    size = int.from_bytes(reader.take(head & 7), "big")
    return uncompress(reader.take(reader.left), size)


def _zstd(data: bytes, size: int | None) -> bytes:
    if size is None or size > 1 << 30:
        raise Malformed("a compressed transaction has a size that isn't possible")
    try:
        from compression import zstd  # Python 3.14

        error: type[Exception] = zstd.ZstdError
        unpack = zstd.ZstdDecompressor().decompress
    except ImportError:
        try:
            import zstandard
        except ImportError:
            raise Malformed(
                "a transaction is compressed. Install zstandard, or use Python 3.14 or later"
            ) from None
        error = zstandard.ZstdError

        def unpack(data: bytes, limit: int) -> bytes:
            with zstandard.ZstdDecompressor().stream_reader(data) as stream:
                return stream.read(limit)

    try:
        result = unpack(data, size + 1)
    except error:
        raise Malformed("a compressed transaction is damaged") from None
    if len(result) != size:
        raise Malformed("a compressed transaction has the wrong size")
    return result


def binlog(source: str | os.PathLike[str] | BinaryIO) -> Iterator[Statement | RowChange]:
    """Read the statements and row changes of a binary log or a relay log, one at a time.

    It reads the file itself, so no other program is needed. With row-based logging the SQL is there
    only when ``binlog_rows_query_log_events`` was on (in MariaDB, ``binlog_annotate_row_events``).
    """
    if isinstance(source, (str, os.PathLike)):
        with open(source, "rb") as file:
            yield from _Binlog(file).read()
    elif isinstance(source, io.TextIOBase) or not hasattr(source, "read"):
        raise TypeError("source must be a path or a file opened in binary mode")
    else:
        yield from _Binlog(source).read()

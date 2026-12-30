"""Decode the column values of row events. The formats are described in MySQL's libbinlogevents."""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any


class Malformed(ValueError):
    """The bytes don't fit the format. The message never contains any of them."""


class Reader:
    """Reads little-endian fields, and never past the end."""

    __slots__ = ("at", "data", "end")

    def __init__(self, data: bytes, at: int = 0, end: int | None = None) -> None:
        self.data = data
        self.at = at
        self.end = len(data) if end is None else end

    @property
    def left(self) -> int:
        return self.end - self.at

    def take(self, size: int) -> bytes:
        at = self.at
        if size < 0 or at + size > self.end:
            raise Malformed("a field goes past the end of its event")
        self.at = at + size
        return self.data[at : at + size]

    def uint(self, size: int) -> int:
        return int.from_bytes(self.take(size), "little")

    def int(self, size: int) -> int:
        return int.from_bytes(self.take(size), "little", signed=True)

    def packed(self) -> int:
        """MySQL's length-encoded integer."""
        first = self.uint(1)
        if first < 251:
            return first
        if first == 252:
            return self.uint(2)
        if first == 253:
            return self.uint(3)
        if first == 254:
            return self.uint(8)
        raise Malformed("a length is not valid")


@dataclass(frozen=True, slots=True)
class PartialJson:
    """Part of a JSON value, from binlog_row_value_options=PARTIAL_JSON. ``data`` is as MySQL wrote it."""

    data: bytes = field(repr=False)


# Column types, from MySQL's field_types.h. MariaDB has added two of its own.
TINY, SHORT, LONG, FLOAT, DOUBLE, TIMESTAMP, LONGLONG, INT24 = 1, 2, 3, 4, 5, 7, 8, 9
DATE, TIME, DATETIME, YEAR, VARCHAR, BIT, TIMESTAMP2, DATETIME2, TIME2 = 10, 11, 12, 13, 15, 16, 17, 18, 19
MARIADB_BLOB_COMPRESSED, MARIADB_VARCHAR_COMPRESSED = 140, 141
VECTOR, JSON, NEWDECIMAL, ENUM, SET, BLOB, STRING, GEOMETRY = 242, 245, 246, 247, 248, 252, 254, 255

INTEGERS = {TINY: 1, SHORT: 2, INT24: 3, LONG: 4, LONGLONG: 8}
NUMERIC = frozenset({*INTEGERS, FLOAT, DOUBLE, NEWDECIMAL})
_ONE_BYTE_META = frozenset(
    {FLOAT, DOUBLE, TIMESTAMP2, DATETIME2, TIME2, VECTOR, JSON, BLOB, GEOMETRY, MARIADB_BLOB_COMPRESSED}
)
_TWO_BYTE_META = frozenset({VARCHAR, BIT, NEWDECIMAL, ENUM, SET, STRING, MARIADB_VARCHAR_COMPRESSED})
_NAMES = {
    TINY: "tinyint", SHORT: "smallint", INT24: "mediumint", LONG: "int", LONGLONG: "bigint",
    FLOAT: "float", DOUBLE: "double", NEWDECIMAL: "decimal", BIT: "bit", YEAR: "year",
    DATE: "date", TIME: "time", TIME2: "time", DATETIME: "datetime", DATETIME2: "datetime",
    TIMESTAMP: "timestamp", TIMESTAMP2: "timestamp", VARCHAR: "varchar", STRING: "char",
    MARIADB_VARCHAR_COMPRESSED: "varchar", BLOB: "blob", MARIADB_BLOB_COMPRESSED: "blob",
    ENUM: "enum", SET: "set", JSON: "json", GEOMETRY: "geometry", VECTOR: "vector",
}  # fmt: skip
_DIGITS_TO_BYTES = (0, 1, 1, 2, 2, 3, 3, 4, 4, 4)


def type_name(kind: int) -> str:
    return _NAMES.get(kind, f"type {kind}")


def read_meta(kind: int, reader: Reader) -> tuple[int, bytes]:
    """The column's real type and its metadata. A char, enum or set column says STRING, with its type inside."""
    if kind in _ONE_BYTE_META:
        return kind, reader.take(1)
    if kind not in _TWO_BYTE_META:
        return kind, b""
    meta = reader.take(2)
    if kind == STRING and meta[0]:
        if meta[0] & 0x30 != 0x30:  # a char of more than 255 bytes keeps two bits of its length here
            return meta[0] | 0x30, bytes([((meta[0] & 0x30) ^ 0x30) >> 4, meta[1]])
        return meta[0], b"\0" + meta[1:]
    return kind, meta


def _fraction(raw: int, digits: int) -> str:
    """The part of a time after the point. ``raw`` counts in the unit that fits its whole bytes."""
    return f".{raw:0{digits + digits % 2}d}"[: digits + 1] if digits else ""


def _clock(packed: int) -> str:
    return f"{packed >> 12:02d}:{packed >> 6 & 63:02d}:{packed & 63:02d}"


def _datetime(packed: int) -> str:
    day = packed >> 17
    months = day >> 5
    return f"{months // 13:04d}-{months % 13:02d}-{day & 31:02d} {_clock(packed & 0x1FFFF)}"


def _decimal(reader: Reader, precision: int, scale: int) -> Decimal:
    if scale > precision:
        raise Malformed("a decimal column is not valid")
    whole, part = divmod(precision - scale, 9), divmod(scale, 9)
    sizes = [(_DIGITS_TO_BYTES[whole[1]], whole[1])] + [(4, 9)] * (whole[0] + part[0])
    sizes.append((_DIGITS_TO_BYTES[part[1]], part[1]))
    data = bytearray(reader.take(sum(size for size, _ in sizes)))
    if not data:
        raise Malformed("a decimal column is not valid")
    negative = not data[0] & 0x80
    data[0] ^= 0x80
    if negative:
        data = bytearray(byte ^ 0xFF for byte in data)
    digits, at = "", 0
    for size, count in sizes:
        if size:
            group = str(int.from_bytes(data[at : at + size], "big")).zfill(count)
            if len(group) > count:
                raise Malformed("a decimal is not valid")
            digits += group
            at += size
    number = digits[: len(digits) - scale] or "0"
    return Decimal(f"{'-' if negative else ''}{number}{'.' + digits[-scale:] if scale else ''}")


def _time2(reader: Reader, digits: int) -> str:
    size = (digits + 1) // 2
    value = int.from_bytes(reader.take(3 + size), "big") - (0x800000 << 8 * size)
    whole, part = divmod(abs(value), 1 << 8 * size)
    return f"{'-' if value < 0 else ''}{_clock(whole)}{_fraction(part, digits)}"


def read_value(kind: int, meta: bytes, unsigned: bool | None, reader: Reader) -> Any:
    if kind in INTEGERS:
        size = INTEGERS[kind]
        return reader.uint(size) if unsigned else reader.int(size)
    if kind in (VARCHAR, MARIADB_VARCHAR_COMPRESSED):
        value = reader.take(reader.uint(2 if int.from_bytes(meta, "little") > 255 else 1))
        return value if kind == VARCHAR else _mariadb_uncompress(value)
    if kind == STRING:
        return reader.take(reader.uint(2 if meta[0] else 1))
    if kind in (BLOB, GEOMETRY, MARIADB_BLOB_COMPRESSED):
        value = reader.take(reader.uint(meta[0]))
        return value if kind != MARIADB_BLOB_COMPRESSED else _mariadb_uncompress(value)
    if kind == VECTOR:
        value = reader.take(reader.uint(meta[0]))
        if len(value) % 4:
            raise Malformed("a vector has a size that isn't possible")
        return list(struct.unpack(f"<{len(value) // 4}f", value))
    if kind == JSON:
        return read_json(reader.take(reader.uint(meta[0])))
    if kind == FLOAT:
        return struct.unpack("<f", reader.take(4))[0]
    if kind == DOUBLE:
        return struct.unpack("<d", reader.take(8))[0]
    if kind == NEWDECIMAL:
        return _decimal(reader, meta[0], meta[1])
    if kind in (ENUM, SET):
        return reader.uint(meta[1])
    if kind == BIT:
        return int.from_bytes(reader.take(meta[1] + (meta[0] > 0)), "big")
    if kind == YEAR:
        value = reader.uint(1)
        return 1900 + value if value else 0
    if kind == DATE:
        value = reader.uint(3)
        return f"{value >> 9:04d}-{value >> 5 & 15:02d}-{value & 31:02d}"
    if kind == DATETIME2:
        digits = meta[0]
        value = int.from_bytes(reader.take(5), "big") - 0x8000000000
        part = int.from_bytes(reader.take((digits + 1) // 2), "big")
        if value < 0:
            raise Malformed("a datetime is not valid")
        return _datetime(value) + _fraction(part, digits)
    if kind == TIMESTAMP2:
        digits = meta[0]
        seconds = int.from_bytes(reader.take(4), "big")
        return _utc(seconds) + _fraction(int.from_bytes(reader.take((digits + 1) // 2), "big"), digits)
    if kind == TIME2:
        return _time2(reader, meta[0])
    # The three below are from tables made before MySQL 5.6.
    if kind == TIMESTAMP:
        return _utc(reader.uint(4))
    if kind == DATETIME:
        value = f"{reader.uint(8):014d}"
        return f"{value[:-10]}-{value[-10:-8]}-{value[-8:-6]} {value[-6:-4]}:{value[-4:-2]}:{value[-2:]}"
    if kind == TIME:
        value = reader.int(3)
        size = abs(value)
        return f"{'-' if value < 0 else ''}{size // 10000:02d}:{size // 100 % 100:02d}:{size % 100:02d}"
    raise Malformed(f"column type {kind} is not supported")


def _utc(seconds: int) -> str:
    if not seconds:
        return "0000-00-00 00:00:00"
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%d %H:%M:%S")


def _mariadb_uncompress(value: bytes) -> bytes:
    """A COMPRESSED column: empty, or a method byte and then the data."""
    if not value:
        return b""
    method, count = value[0] >> 4, value[0] & 7
    if method == 0:
        return value[1:]
    if method != 8:
        raise Malformed("a compressed column uses an unknown method")
    size = int.from_bytes(value[1 : 1 + count], "big")
    return uncompress(value[1 + count :], size, raw=bool(value[0] & 8))


def uncompress(data: bytes, size: int, raw: bool = False) -> bytes:
    if size > 1 << 30:  # nothing in a server can be larger than max_allowed_packet
        raise Malformed("compressed data is larger than MySQL allows")
    try:
        result = zlib.decompressobj(-15 if raw else 15).decompress(data, size + 1)
    except zlib.error:
        raise Malformed("compressed data is damaged") from None
    if len(result) != size:
        raise Malformed("compressed data has the wrong size")
    return result


def read_json(data: bytes) -> Any:
    """MySQL's binary JSON as Python data. Decimals become Decimal, times become text, other data bytes."""
    if not data:  # MySQL reads this as null. Old UPDATE IGNORE statements could store it
        return None
    return _json(data[0], data, 1, 0, _Budget(len(data)))


class _Budget:
    """Damaged JSON can point many times to the same bytes, and grow without end. Real JSON uses each byte once."""

    __slots__ = ("left",)

    def __init__(self, left: int) -> None:
        self.left = left

    def spend(self, size: int) -> int:
        self.left -= size
        if self.left < 0:
            raise Malformed("JSON uses the same bytes twice")
        return size


def _json(kind: int, data: bytes, at: int, depth: int, budget: _Budget) -> Any:
    if depth > 100:  # MySQL's own limit
        raise Malformed("JSON is nested too deeply")
    reader = Reader(data, at)
    budget.spend(1)
    if kind in (0, 1, 2, 3):
        return _json_container(data, at, is_object=kind < 2, wide=bool(kind & 1), depth=depth, budget=budget)
    if kind == 4:
        return _literal(reader.uint(1))
    if kind in (5, 7, 9):
        return reader.int({5: 2, 7: 4, 9: 8}[kind])
    if kind in (6, 8, 10):
        return reader.uint({6: 2, 8: 4, 10: 8}[kind])
    if kind == 11:
        return struct.unpack("<d", reader.take(8))[0]
    if kind == 12:
        return _json_text(reader.take(budget.spend(_json_length(reader))))
    if kind == 15:
        return _json_opaque(reader.uint(1), Reader(reader.take(budget.spend(_json_length(reader)))))
    raise Malformed("JSON has an unknown type")


def _literal(value: int) -> bool | None:
    if value > 2:
        raise Malformed("JSON has an unknown literal")
    return (None, True, False)[value]


def _json_text(value: bytes) -> str:
    return value.decode("utf-8", "surrogateescape")


def _json_length(reader: Reader) -> int:
    length = 0
    for shift in range(0, 35, 7):
        byte = reader.uint(1)
        length |= (byte & 127) << shift
        if byte < 128:
            return length
    raise Malformed("a JSON length is not valid")


def _json_opaque(kind: int, reader: Reader) -> Any:
    if kind == NEWDECIMAL:
        return _decimal(reader, reader.uint(1), reader.uint(1))
    if kind in (DATE, TIME, DATETIME, TIMESTAMP):
        value = reader.int(8)
        whole, micros = divmod(abs(value), 1 << 24)
        if kind == TIME:
            return f"{'-' if value < 0 else ''}{_clock(whole)}.{micros:06d}"
        return _datetime(whole)[:10] if kind == DATE else f"{_datetime(whole)}.{micros:06d}"
    return reader.take(reader.left)


def _json_container(
    data: bytes, start: int, *, is_object: bool, wide: bool, depth: int, budget: _Budget
) -> Any:
    size = 4 if wide else 2
    head = Reader(data, start)
    count, total = head.uint(size), head.uint(size)
    if start + total > len(data) or total < 2 * size + count * ((size + 2) * is_object + size + 1):
        raise Malformed("a JSON size is not valid")
    end = start + total
    budget.spend(count * (size + 1))
    keys = []
    for _ in range(count if is_object else 0):
        offset, length = head.uint(size), head.uint(2)
        keys.append(_json_text(Reader(data, start + offset, end).take(budget.spend(length))))
    values = []
    for _ in range(count):
        kind, inline = head.uint(1), head.take(size)
        if kind == 4:
            values.append(_literal(inline[0]))
        elif kind in (5, 6) or (wide and kind in (7, 8)):
            values.append(int.from_bytes(inline, "little", signed=kind in (5, 7)))
        else:
            values.append(_json(kind, data, start + int.from_bytes(inline, "little"), depth + 1, budget))
    return dict(zip(keys, values, strict=True)) if is_object else values

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

from ._files import Lines, Source, SourceError, open_lines, text

_ROW = re.compile(rb"\*{27} (\d+)\. row \*{27}\r?\n?")
_SAMPLE = re.compile(rb"TS (\d+)\.(\d{1,9}) \d{4}-\d\d-\d\d \d\d:\d\d:\d\d\r?\n?")
# An interactive client prints this and an empty line after the last row.
_COUNT = re.compile(rb"(\d+) rows? in set(?:, \d+ warnings?)? \([^()\n]* sec\)\r?\n?")
_FIELDS = ("Id", "User", "Host", "db", "Command", "Time", "State", "Info")
# MariaDB and Percona Server print these after Info.
_AFTER_INFO = ("Progress", "Time_ms", "Rows_sent", "Rows_examined")


@dataclass(frozen=True, slots=True)
class ProcesslistRow:
    """One connection. Its repr leaves the SQL out, because it can hold values."""

    sample_time: datetime | None  # from a TS line before the rows
    id: int
    user: str
    host: str
    db: str | None
    command: str
    time: int | None
    state: str | None
    sql: str | None = field(repr=False)
    truncated: bool  # True when the SQL was cut off, or may have been
    extra: dict[str, str]  # the fields after Info
    line: int


def _starts_row(line: bytes, following: bytes, number: int | None) -> bool:
    """A row marker can also be text inside a query. A real one has the right number and is followed by Id."""
    match = _ROW.fullmatch(line)
    return bool(
        match and (number is None or int(match[1]) == number) and re.match(rb" +Id: \d+\r?\n?$", following)
    )


def _ends_rows(line: bytes, following: bytes, number: int) -> bool:
    match = _COUNT.fullmatch(line)
    return bool(match and int(match[1]) == number and not following.strip(b"\r\n"))


def _null(value: str) -> str | None:
    return None if value == "NULL" else value


def _read_row(
    lines: Lines, number: int, sample: datetime | None, full: bool, crlf: bool
) -> ProcesslistRow:
    first_line = lines.number
    values: dict[str, str] = {}
    width = 0
    label = line = b""
    for name in _FIELDS:
        line = lines.next() or b""
        if not line:
            raise SourceError(f"the file ends before {name}", lines.number)
        if name == "Id":
            width = line.index(b":")  # names are aligned right, so this is the longest name
        label = name.encode().rjust(width) + b": "
        if not line.startswith(label):
            raise SourceError(f"expected {name}", lines.number)
        if name != "Info":
            values[name] = text(line[len(label) :].rstrip(b"\r\n"))
    info = [line[len(label) :]]
    while (ahead := lines.peek()) and not _starts_row(ahead, lines.peek(1), number + 1):
        if _SAMPLE.fullmatch(ahead) and (_starts_row(lines.peek(1), lines.peek(2), 1) or not lines.peek(1)):
            break
        if _ends_rows(ahead, lines.peek(1), number):
            break
        info.append(lines.next() or b"")
    if crlf:  # the terminal or the system made them, not the query
        info = [part[:-2] + b"\n" if part.endswith(b"\r\n") else part for part in info]
    cut = not info[-1].endswith(b"\n")

    # Longer names than Command mean that there are fields after Info.
    extra: dict[str, str] = {}
    if width > len("Command"):
        while len(info) > 1:
            match = re.fullmatch(rb" *(\w+): (.*?)\r?\n?", info[-1])
            name = match[1].decode() if match else ""
            if not match or name not in _AFTER_INFO or name in extra or info[-1].index(b":") != width:
                break
            extra[name] = text(match[2])
            info.pop()
        cut = cut or not any(len(name) == width for name in extra)
        extra = dict(reversed(extra.items()))

    data = b"".join(info)
    sql = _null(text(data[:-1] if data.endswith(b"\n") else data))
    if sql is not None and not full and len(sql) >= 100:
        cut = True
    try:
        connection = int(values["Id"])
        seconds = None if values["Time"] == "NULL" else int(values["Time"])
    except ValueError:
        raise SourceError("Id and Time must be numbers", first_line) from None
    return ProcesslistRow(
        sample, connection, values["User"], values["Host"], _null(values["db"]), values["Command"],
        seconds, _null(values["State"]), sql, cut, extra, first_line,
    )  # fmt: skip


def processlist(source: Source, *, full: bool = True) -> Iterator[ProcesslistRow]:
    r"""Read the output of ``SHOW FULL PROCESSLIST\G``, which has one field on each line.

    A file can hold many samples. ``sample_time`` tells them apart if each starts with a line
    ``TS <seconds since 1970>.<fraction> <date> <time>``, and is None without such lines. Pass
    ``full=False`` for ``SHOW PROCESSLIST`` without FULL, which cuts SQL at 100 characters.
    """
    with open_lines(source) as lines:
        sample: datetime | None = None
        number = 0
        while (line := lines.next()) is not None:
            if match := _SAMPLE.fullmatch(line):
                micros = int(match[2].ljust(9, b"0")[:6])
                sample = datetime.fromtimestamp(int(match[1]), UTC).replace(microsecond=micros)
                number = 0
            elif _starts_row(line, lines.peek(), number + 1) or _starts_row(line, lines.peek(), 1):
                number = int(_ROW.fullmatch(line)[1])  # type: ignore[index]
                yield _read_row(lines, number, sample, full, line.endswith(b"\r\n"))
            elif line.strip() and not _ends_rows(line, lines.peek(), number):
                raise SourceError("expected a row or a TS line", lines.number)

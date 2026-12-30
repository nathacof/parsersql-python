from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, tzinfo

from ._files import Lines, Source, SourceError, open_lines, text

# MySQL 5.7 and later: every line has a time with a zone.
_NEW = re.compile(
    rb"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}(?:Z|[+-]\d\d:\d\d))\t *(\d+) ([A-Za-z][A-Za-z_ ]{0,38})\t(.*)",
    re.DOTALL,
)
# MySQL 5.6 and MariaDB: a time without a zone, and only when the second has changed.
_OLD = re.compile(rb"(?:(\d{6} [ \d]\d:\d\d:\d\d)\t|\t\t) *(\d+) ([A-Za-z][A-Za-z_ ]{0,38})\t(.*)", re.DOTALL)
# The server writes these three lines when it starts and when the log is flushed.
_HEADER = (
    re.compile(rb".+, Version: .+ started with:\r?\n"),
    re.compile(rb"Tcp port: .*\n"),
    re.compile(rb"Time\s+Id Command\s+Argument\r?\n?"),
)
_SQL_COMMANDS = frozenset({"Query", "Prepare", "Execute"})


@dataclass(frozen=True, slots=True)
class LogEntry:
    """One entry of a general log. Its repr leaves the argument out, because it can hold values."""

    time: datetime | None  # None before the first time in the file
    time_carried: bool  # True when the time comes from an earlier line
    thread_id: int
    command: str  # Query, Connect, Init DB, Quit, ...
    argument: str = field(repr=False)
    truncated: bool  # True when the file ends in the middle of this entry
    line: int

    @property
    def sql(self) -> str | None:
        """The statement, or None for an entry that isn't one, such as Connect."""
        return self.argument if self.command in _SQL_COMMANDS else None


def _new_time(value: bytes) -> datetime | None:
    try:
        return datetime.fromisoformat(value.decode("ascii"))
    except ValueError:
        return None


def _old_time(value: bytes, tz: tzinfo | None) -> datetime | None:
    try:
        year, month, day = int(value[0:2]), int(value[2:4]), int(value[4:6])
        return datetime(
            2000 + year, month, day, int(value[7:9]), int(value[10:12]), int(value[13:15]), tzinfo=tz
        )
    except ValueError:
        return None


def _is_header(line: bytes, lines: Lines) -> bool:
    return bool(
        _HEADER[0].fullmatch(line)
        and _HEADER[1].fullmatch(lines.peek(0))
        and _HEADER[2].fullmatch(lines.peek(1))
    )


def general_log(
    source: Source, *, tz: tzinfo | None = None, skip_partial_start: bool = False
) -> Iterator[LogEntry]:
    """Read the entries of a MySQL or MariaDB general log, one at a time.

    ``tz`` is the server's time zone. It is used only for MySQL 5.6 and MariaDB, whose
    logs don't say. ``skip_partial_start`` is for a file that begins in the middle of an
    entry, as the output of ``tail`` does.
    """
    with open_lines(source) as lines:
        style: re.Pattern[bytes] | None = None  # one file has one style, until the server restarts
        last_time: datetime | None = None
        start: tuple[datetime | None, bool, int, str, int] | None = None
        parts: list[bytes] = []

        def finish() -> LogEntry | None:
            if start is None:
                return None
            time, carried, thread_id, command, number = start
            argument = b"".join(parts)
            cut = not argument.endswith(b"\n")
            return LogEntry(
                time, carried, thread_id, command, text(argument if cut else argument[:-1]), cut, number
            )

        while (line := lines.next()) is not None:
            if _is_header(line, lines):
                if entry := finish():
                    yield entry
                lines.next()
                lines.next()
                start, parts, style, last_time = None, [], None, None
                continue
            found = None
            for pattern in (style,) if style else (_NEW, _OLD):
                match = pattern.fullmatch(line)
                if not match:
                    continue
                time = None
                if match[1]:
                    time = _new_time(match[1]) if pattern is _NEW else _old_time(match[1], tz)
                    if time is None:  # looks like a time, but isn't one
                        continue
                found = (match, time, pattern)
                break
            if found:
                if entry := finish():
                    yield entry
                match, time, style = found
                carried = time is None and last_time is not None
                last_time = time or last_time
                start = (last_time, carried, int(match[2]), match[3].decode("ascii"), lines.number)
                parts = [match[4]]
            elif start is not None:
                parts.append(line)
            elif not skip_partial_start:
                raise SourceError("this isn't the start of a general log entry", lines.number)
        if entry := finish():
            yield entry

from __future__ import annotations

import io
import os
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from typing import BinaryIO

Source = str | os.PathLike[str] | BinaryIO


class SourceError(ValueError):
    """The file isn't in the format that was expected. It never contains text from the file."""

    def __init__(self, message: str, line: int | None = None, *, position: int | None = None) -> None:
        super().__init__(f"line {line}: {message}" if position is None else f"byte {position}: {message}")
        self.line = line  # in a text file
        self.position = position  # in a binary log


class Lines:
    """The lines of a file, with their numbers, and a way to look ahead."""

    def __init__(self, file: BinaryIO) -> None:
        self._file = file
        self._ahead: deque[bytes] = deque()
        self.number = 0  # of the line that next() returned last

    def next(self) -> bytes | None:
        line = self._ahead.popleft() if self._ahead else self._read()
        if line:
            self.number += 1
        return line or None

    def peek(self, distance: int = 0) -> bytes:
        while len(self._ahead) <= distance:
            line = self._read()
            if not line:
                return b""
            self._ahead.append(line)
        return self._ahead[distance]

    def _read(self) -> bytes:
        return self._file.readline()


@contextmanager
def open_lines(source: Source) -> Iterator[Lines]:
    if isinstance(source, (str, os.PathLike)):
        with open(source, "rb") as file:
            yield Lines(file)
    elif isinstance(source, io.TextIOBase) or not hasattr(source, "readline"):
        raise TypeError("source must be a path or a file opened in binary mode")
    else:
        yield Lines(source)


def text(data: bytes) -> str:
    return data.decode("utf-8", "surrogateescape")

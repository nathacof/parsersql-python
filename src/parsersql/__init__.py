"""Parse MySQL and PostgreSQL statements with ProxySQL's ParserSQL."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Literal, NamedTuple

from . import _core
from ._core import Node
from ._version import PARSERSQL_VERSION, __version__

__all__ = [
    "PARSERSQL_VERSION",
    "Digest",
    "LimitError",
    "Node",
    "ParseError",
    "ParserSQLError",
    "Statement",
    "UnsupportedError",
    "__version__",
    "digest",
    "parse",
    "walk",
]

Dialect = Literal["mysql", "postgresql"]
DEFAULT_MAX_MEMORY = 4 * 1024 * 1024


class ParserSQLError(ValueError):
    """The base of every error this module raises about SQL. It never contains the SQL."""


class ParseError(ParserSQLError):
    """The SQL is broken, or part of it was left unread.

    ``offset`` counts bytes from the start of the SQL, or is None when the parser didn't say.
    """

    def __init__(self, message: str, offset: int | None = None, statement_type: str = "UNKNOWN") -> None:
        super().__init__(message if offset is None else f"{message} at byte {offset}")
        self.offset = offset
        self.statement_type = statement_type


class LimitError(ParserSQLError):
    """The SQL is too large or too deeply nested. It says nothing about the syntax."""


class UnsupportedError(ParserSQLError):
    """ParserSQL can't do this with the SQL mode that was asked for."""


class Digest(NamedTuple):
    text: str
    hash: int
    method: str  # 'tree' or 'tokens'. Hashes from the two can't be compared.
    complete: bool  # False when it was cut off, has more statements, or left no text


class Statement:
    """One parsed statement. Its nodes stay valid for as long as you keep any of them."""

    __slots__ = ("_tree", "root")

    def __init__(self, tree: Any) -> None:
        self._tree = tree
        self.root: Node | None = _core.root(tree)

    @property
    def type(self) -> str:
        """SELECT, INSERT, CREATE and so on, or UNKNOWN."""
        return self._tree.type

    @property
    def complete(self) -> bool:
        """True when all of the SQL was read. ``root`` can still be None, as for COMMIT."""
        return self._tree.complete

    @property
    def remaining(self) -> str | None:
        """The text that was left unread. It can hold values."""
        return self._tree.remaining

    @property
    def has_executable_comments(self) -> bool:
        """True when a ``/*! */`` or ``/*M! */`` comment was left out of the tree. The server may run it."""
        return self._tree.has_executable_comments

    def sql(self) -> str:
        """Write the statement as SQL."""
        return _sql(self._need_root())

    def to_dict(self) -> dict[str, Any]:
        return self._need_root().to_dict()

    def walk(self) -> Iterator[Node]:
        return walk(self._need_root())

    def _need_root(self) -> Node:
        if self.root is None:
            raise UnsupportedError(f"ParserSQL has no tree for this {self.type} statement")
        return self.root

    def __repr__(self) -> str:
        return f"<Statement {self.type}{'' if self.complete else ' incomplete'}>"


def _sql(node: Node) -> str:
    try:
        return node.sql()
    except _core.OutputLimitError as error:
        raise LimitError(str(error)) from None


def walk(node: Node) -> Iterator[Node]:
    """This node and everything under it, parents first."""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children))


def _options(
    dialect: str,
    ansi_quotes: bool,
    backslash_escapes: bool,
    standard_conforming_strings: bool,
    max_memory: int,
) -> Any:
    if dialect not in ("mysql", "postgresql"):
        raise ValueError("dialect must be 'mysql' or 'postgresql'")
    if max_memory < 4096:
        raise ValueError("max_memory must be at least 4096 bytes")
    if dialect == "mysql" and not standard_conforming_strings:
        raise ValueError("standard_conforming_strings is a PostgreSQL setting")
    if dialect == "postgresql" and (ansi_quotes or not backslash_escapes):
        raise ValueError("ansi_quotes and backslash_escapes are MySQL settings")
    return _core.Options(
        dialect == "mysql", ansi_quotes, backslash_escapes, standard_conforming_strings, max_memory
    )


def parse(
    sql: str | bytes,
    *,
    dialect: Dialect,
    partial: bool = False,
    ansi_quotes: bool = False,
    backslash_escapes: bool = True,
    standard_conforming_strings: bool = True,
    max_memory: int = DEFAULT_MAX_MEMORY,
) -> Statement:
    """Parse one statement, and raise ParseError unless all of it was read.

    ``partial=True`` returns what there is instead: check ``complete``. Statements that
    ParserSQL only recognizes, such as SHOW and GRANT, need it.
    """
    tree = _core.parse(
        sql, _options(dialect, ansi_quotes, backslash_escapes, standard_conforming_strings, max_memory)
    )
    if tree.complete:
        return Statement(tree)
    if tree.limit_exceeded:
        raise LimitError(tree.message)
    if partial:
        return Statement(tree)
    unread = tree.unread
    offset = unread if unread >= 0 else (tree.error_offset or None)
    raise ParseError(tree.message or "SQL not understood", offset, tree.type)


def digest(
    sql: str | bytes,
    *,
    dialect: Dialect,
    method: Literal["auto", "tokens"] = "auto",
    ansi_quotes: bool = False,
    backslash_escapes: bool = True,
    standard_conforming_strings: bool = True,
    max_memory: int = DEFAULT_MAX_MEMORY,
) -> Digest:
    """Replace the values with ``?`` and hash the result.

    ``auto`` uses the tree when the statement parses, and the words when it doesn't.
    To count statements, use ``tokens``: one method for all of them.
    """
    if method not in ("auto", "tokens"):
        raise ValueError("method must be 'auto' or 'tokens'")
    options = _options(dialect, ansi_quotes, backslash_escapes, standard_conforming_strings, max_memory)
    try:
        text, value, from_tree, complete = _core.digest(sql, options, method == "tokens")
    except _core.OutputLimitError as error:
        raise LimitError(str(error)) from None
    if not from_tree:
        quote, escape = (b'"', b"\\") if isinstance(sql, bytes) else ('"', "\\")
        if ansi_quotes and quote in sql:  # type: ignore[operator]
            raise UnsupportedError("the word-by-word digest doesn't know ANSI_QUOTES")
        if not standard_conforming_strings and escape in sql:  # type: ignore[operator]
            raise UnsupportedError("the word-by-word digest doesn't know standard_conforming_strings=off")
    return Digest(text, value, "tree" if from_tree else "tokens", complete)

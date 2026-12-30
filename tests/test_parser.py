"""Mostly negative tests: what a plain wrapper around ParserSQL would get wrong."""

import gc
import json
import sys
import threading

import pytest

import parsersql
from parsersql import LimitError, ParseError, UnsupportedError, digest, parse

EMPTY_HASH = 14695981039346656037


def my(sql, **options):
    return parse(sql, dialect="mysql", **options)


def dig(sql, **options):
    return digest(sql, dialect="mysql", **options)


# Habit 1: the library says OK to SQL it didn't read.


@pytest.mark.parametrize(
    ("sql", "offset"),
    [
        ("SELEC 1", 6),
        ("SELECT * FROM t WHERE a=1 garbage here now", 26),
        ("SELECT 1; DROP TABLE t", 10),
        ("SELECT 1 +", 9),
        ("SHOW TABLES", 5),
        ("COMMIT garbage", 7),
        ("DROP TABLE a, b", 12),
        ("SELECT a FROM t WHERE x IN (1,2", 27),
    ],
)
def test_unread_sql_is_an_error_with_a_position(sql, offset):
    with pytest.raises(ParseError) as caught:
        my(sql)
    assert caught.value.offset == offset
    statement = my(sql, partial=True)
    assert not statement.complete
    assert sql.endswith(statement.remaining)


@pytest.mark.parametrize(
    "sql", ["", "   ", ";", "-- only a comment", "/* c */", "/*!80014 SET @a=1 */", b"\x00", b"\xff"]
)
def test_nothing_to_parse_is_an_error(sql):
    with pytest.raises(ParseError):
        my(sql)
    assert my(sql, partial=True).root is None


@pytest.mark.parametrize(
    "sql", ["SELECT 1;", "SELECT 1 ; ", "SELECT 1;;", "SELECT 1; -- done", "COMMIT", "DROP TABLE t;"]
)
def test_complete_statements_pass(sql):
    assert my(sql).complete


def test_a_statement_without_a_tree_says_so():
    statement = my("COMMIT")
    assert statement.type == "COMMIT"
    assert statement.root is None
    with pytest.raises(UnsupportedError):
        statement.to_dict()


# Habit 2: a digest without memory returns the hash of nothing.


@pytest.mark.parametrize(
    "sql", ["SELECT " + ",".join("1" * 200_000), "INSERT INTO t VALUES " + ",".join(["(x,y)"] * 200_000)]
)
def test_a_large_digest_is_real(sql):
    result = dig(sql)
    assert result.text
    assert result.hash != EMPTY_HASH
    assert result.method == "tokens"


def test_large_statements_have_different_digests():
    assert dig("SELECT " + "a," * 200_000 + "1").hash != dig("SELECT " + "b," * 200_000 + "1").hash


def test_the_memory_limit_is_an_option():
    sql = "INSERT INTO t VALUES " + ",".join(["(1,'abc',2,3,NULL)"] * 20_000)
    with pytest.raises(LimitError):
        my(sql)
    with pytest.raises(LimitError):
        my(sql, partial=True)
    assert my(sql, max_memory=64 * 1024 * 1024).complete


@pytest.mark.parametrize("method", ["auto", "tokens"])
@pytest.mark.parametrize("sql", ["", ";", "-- x", "/*!80000 SELECT 1 */", "``", " `` ; "])
def test_a_digest_of_nothing_is_not_complete(sql, method):
    result = dig(sql, method=method)
    assert (result.text, result.hash, result.complete) == ("", EMPTY_HASH, False)


# Habit 3: two digests that can't be compared.


def test_the_method_is_reported_and_can_be_fixed():
    sql = "SELECT a FROM T t1 WHERE b = TRUE"
    tree, tokens = dig(sql), dig(sql, method="tokens")
    assert (tree.method, tokens.method) == ("tree", "tokens")
    assert tree.text == "SELECT a FROM T AS t1 WHERE b = ?"
    assert tokens.text == "SELECT a FROM T t1 WHERE b = TRUE"
    assert tree.hash != tokens.hash


# Habit 4: a tree that points into memory it doesn't own.


def test_nodes_outlive_their_statement():
    nodes = [my("SELECT na" + f"me{i} FROM users WHERE id = {i}").root.children[0] for i in range(2000)]
    gc.collect()
    for _ in range(2000):
        my("SELECT 'overwrite', 'overwrite', 'overwrite'")
    assert [node.sql() for node in nodes] == [f"name{i}" for i in range(2000)]


def test_nodes_compare_by_identity():
    root = my("SELECT a, a").root
    assert root.children[0] == root.children[0]
    assert hash(root.children[0]) == hash(root.children[0])
    first, second = root.children[0].children
    assert first != second
    assert first != None
    assert first != "a"


# Habit 5: errors must help, and must not leak.


@pytest.mark.parametrize(
    "sql",
    [
        "SET PASSWORD FOR 'u'@'%' = 'hunter2'",
        "CREATE USER u IDENTIFIED BY 'hunter2'",
        "SELECT 'hunter2' 'x' y z",
    ],
)
def test_errors_and_reprs_never_contain_sql(sql):
    with pytest.raises(ParseError) as caught:
        my(sql)
    assert "hunter2" not in str(caught.value) + repr(caught.value)
    assert "hunter2" not in repr(my(sql, partial=True))
    node = my("SELECT 'hunter2'").root
    assert all("hunter2" not in repr(item) for item in parsersql.walk(node))


# Habit 6: a cut-off query leaks the value it was cut in.

SECRETS = [
    "SELECT a FROM t WHERE name = 'hunter2' AND b = 1",
    'SELECT a FROM t WHERE name = "hunter2"',
    "SELECT a FROM t WHERE name IN ('x', 'hunter2')",
    "SELECT /* hunter2 */ a FROM t -- hunter2",
    "SET PASSWORD FOR 'u'@'%' = 'hunter2'",
    "CREATE USER 'u'@'%' IDENTIFIED WITH 'p' AS 'hunter2'",
    "CHANGE REPLICATION SOURCE TO SOURCE_PASSWORD='hunter2'",
    "INSERT INTO t VALUES (1,'it''s hunter2'),(2,'a\\'hunter2')",
    "SELECT N'hunter2', _utf8mb4'hunter2', x'68756e74657232'",
]


@pytest.mark.parametrize("method", ["auto", "tokens"])
@pytest.mark.parametrize("sql", SECRETS)
def test_no_value_leaks_wherever_the_query_is_cut(sql, method):
    for end in range(len(sql) + 1):
        text = dig(sql[:end], method=method).text
        assert "hun" not in text, sql[:end]
        assert "687" not in text, sql[:end]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 'hunter2'",
        "SELECT E'\\'hunter2'",
        "SELECT $$hunter2$$",
        "SELECT $x$hunter2$x$",
        "ALTER ROLE u PASSWORD 'hunter2'",
    ],
)
def test_no_value_leaks_in_postgresql(sql):
    for end in range(len(sql) + 1):
        assert "hun" not in digest(sql[:end], dialect="postgresql").text, sql[:end]


def test_a_cut_off_digest_says_so():
    assert dig("SELECT a FROM t WHERE b = 'x").complete is False
    assert dig("SELECT 1; DROP TABLE t").complete is False
    assert dig("SHOW TABLES").complete is True
    assert dig("SELECT 1;").complete is True


# What the server would run and the tree doesn't show.


@pytest.mark.parametrize("sql", ["SELECT 1 /*!80000 + 1 */", "SELECT 1 /*M!100100 + 1 */"])
def test_executable_comments_are_reported(sql):
    assert my(sql).has_executable_comments
    assert not my("SELECT 1 /* + 1 */").has_executable_comments


# Text, bytes and SQL modes.


@pytest.mark.parametrize("sql", [b"SELECT 1\x00", b"SELECT 1;\x00", b"INSERT INTO t VALUES (1,'a')\x00"])
def test_one_nul_byte_at_the_end_is_the_end(sql):
    """Some clients send one, and the server accepts it."""
    assert my(sql).complete
    assert dig(sql) == dig(sql[:-1])
    assert dig(sql, method="tokens") == dig(sql[:-1], method="tokens")
    assert dig(sql).complete


@pytest.mark.parametrize("sql", [b"SELECT 1\x00\x00", b"SELECT 1\x00 + 1", b"SELECT 'a\x00"])
def test_other_nul_bytes_are_not(sql):
    with pytest.raises(ParseError):
        my(sql)
    assert not dig(sql, method="tokens").complete


@pytest.mark.parametrize("sql", [b"SELECT '\xff\xfe'", b"SELECT 'a\x00b'", "SELECT 'h\u00e9\u4e16'".encode()])
def test_bytes_survive(sql):
    assert my(sql).sql().encode("utf-8", "surrogateescape") == sql
    assert my(sql.decode("utf-8", "surrogateescape")).sql() == my(sql).sql()


def test_offsets_count_bytes():
    with pytest.raises(ParseError) as caught:
        my("SELECT '\u4e16' FROM t WHERE a = 1 b c")
    assert caught.value.offset == len("SELECT '\u4e16' FROM t WHERE a = 1 ".encode())


@pytest.mark.parametrize("bad", [None, 5, bytearray(b"SELECT 1"), ["SELECT 1"]])
def test_only_str_and_bytes(bad):
    with pytest.raises(TypeError):
        my(bad)


def test_sql_modes_change_the_result():
    assert "LITERAL_STRING" in {n.type for n in my('SELECT "a"').walk()}
    assert "LITERAL_STRING" not in {n.type for n in my('SELECT "a"', ansi_quotes=True).walk()}
    assert my(r"SELECT 'a\'", backslash_escapes=False).complete
    with pytest.raises(ParseError):
        my(r"SELECT 'a\'")


def test_modes_the_digest_cannot_follow_are_refused():
    assert dig('SELECT "a" FROM t', ansi_quotes=True).text == 'SELECT "a" FROM t'
    assert dig("SHOW TABLES", ansi_quotes=True).method == "tokens"
    with pytest.raises(UnsupportedError):
        dig('SELECT "a" FROM t', ansi_quotes=True, method="tokens")


def test_options_are_checked():
    with pytest.raises(TypeError):
        parse("SELECT 1")
    for options in (
        {"dialect": "oracle"},
        {"dialect": "mysql", "max_memory": 1},
        {"dialect": "postgresql", "ansi_quotes": True},
        {"dialect": "mysql", "standard_conforming_strings": False},
    ):
        with pytest.raises(ValueError):
            parse("SELECT 1", **options)
    with pytest.raises(ValueError):
        dig("SELECT 1", method="tree")


# Size and depth.


def test_nesting_is_limited():
    with pytest.raises(LimitError):
        my("SELECT " + "(" * 300 + "1" + ")" * 300)
    with pytest.raises(LimitError):
        my("SELECT " + "+".join("1" * 3000))
    statement = my("SELECT " + "+".join("1" * 1900))
    assert sum(1 for _ in statement.walk()) > 3000
    assert statement.sql()
    tree = statement.to_dict()
    try:
        json.dumps(tree)
    except RecursionError:
        pass
    del tree


# Threads share nothing.


def test_threads():
    expected = dig("SELECT a FROM t WHERE id = 1 AND x = 'a'")
    wrong = []

    def work(number):
        for i in range(2000):
            if dig(f"SELECT a FROM t WHERE id = {i} AND x = '{number}'") != expected:
                wrong.append(i)

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=work, args=(number,)) for number in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.setswitchinterval(interval)
    assert not wrong


def test_the_readme_example():
    statement = my("SELECT a FROM t WHERE id = 7")
    assert statement.type == "SELECT"
    assert statement.sql() == "SELECT a FROM t WHERE id = 7"
    assert dig("SELECT a FROM t WHERE id = 7").text == "SELECT a FROM t WHERE id = ?"
    assert my("CREATE TABLE t (a int)").type == "CREATE"
    assert my("DELETE FROM t").type == "DELETE"
    assert parse("SELECT DISTINCT ON (a) a FROM t WHERE x = $1", dialect="postgresql").complete

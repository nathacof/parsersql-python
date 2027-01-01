# parsersql-python

Parse MySQL and PostgreSQL statements from Python with [ParserSQL](https://github.com/ProxySQL/ParserSQL), the parser that ProxySQL can use. It also
reads statements out of a MySQL general log, a binary log, a relay log and the output of `SHOW FULL PROCESSLIST\G`.

**This is an independent project. It isn't an official ProxySQL project, and the ProxySQL team doesn't make or endorse it.**

```bash
pip install parsersql-python
```

Then `import parsersql`. It needs Python 3.11 or later. There are packages for Linux (also Alpine) and macOS on Intel and ARM, and for Windows on Intel.

```python
import parsersql

s = parsersql.parse("SELECT a FROM t WHERE id = 7", dialect="mysql")
s.type  # 'SELECT'
s.sql()  # 'SELECT a FROM t WHERE id = 7'
[n.type for n in s.walk()]
s.to_dict()  # plain Python data

d = parsersql.digest("SELECT a FROM t WHERE id = 7", dialect="mysql")
d.text  # 'SELECT a FROM t WHERE id = ?'
d.hash  # 64-bit integer
d.method  # 'tree' or 'tokens'
d.complete  # False when the SQL was cut off, or the digest is empty
```

`dialect` has no default, because the two read the same text differently. SQL can be `str` or `bytes`, and bytes that aren't UTF-8 are kept. Positions count bytes.

## Reading logs

```python
from parsersql import sources

for entry in sources.general_log("general.log"):
    if entry.sql is not None and not entry.truncated:
        print(entry.time, entry.thread_id, parsersql.digest(entry.sql, dialect="mysql").text)

for row in sources.processlist("processlist.txt"):
    print(row.id, row.user, row.time, row.sql)
```

All of them read one record at a time. They stop with `SourceError`, and a position, at text they don't understand.

| | General log, processlist, binary log and relay log | Parser |
|---|---|---|
| MySQL 8.0 and later | tested on 8.0, 8.4 and 9.7 | yes |
| Percona Server 8.0 | tested | yes |
| MySQL 5.6 and 5.7 | tested | yes, except some SQL that 8.0 removed |
| MariaDB | tested on 10.11 | ordinary queries. Most MariaDB-only SQL raises `ParseError` |

- MySQL 5.6 and MariaDB write the time only when the second changes, and without a time zone. `time_carried` says when a time was carried over from an
  earlier line. Pass `tz=` to get times with a zone.
- A general log can't be read with certainty. A string with a line break in it can hold text that looks exactly like the next entry.
- The general log and the processlist don't say which SQL mode was on. If you use `ANSI_QUOTES` or `NO_BACKSLASH_ESCAPES`, pass `ansi_quotes=True` or
  `backslash_escapes=False` to `parse` and `digest`.
- `EXECUTE` in SQL makes two entries, `Query` and `Execute`, and `PREPARE` makes `Query` and `Prepare`. Count by `entry.command` if that matters.

One core read, parsed and digested about 57,000 entries a second in a test with one mid-sized query, or 149,000 with `method="tokens"`.

### Processlists

It reads the output of `SHOW FULL PROCESSLIST\G`: saved to a file, or copied from a terminal.

```bash
mysql -e 'SHOW FULL PROCESSLIST\G' > processlist.txt
```

```
*************************** 1. row ***************************
     Id: 8
   User: app
   Host: localhost
     db: shop
Command: Query
   Time: 1
  State: User sleep
   Info: select sleep(4)
```

To take many samples in one file, put a line with the time before each. `row.sample_time` then tells them apart, and is `None` without those lines:

```bash
for i in $(seq 10); do
  date '+TS %s.%N %F %T'
  mysql -e 'SHOW FULL PROCESSLIST\G'
  sleep 1
done > processlist.txt
```

- **Use `\G`, not `;`.** The table that `;` prints can't be read.
- **Copy only the rows,** and the `3 rows in set` line if you like. A prompt such as `mysql>` is an error.
- **Without `FULL`, SQL is cut at 100 characters.** Pass `full=False` for such a file.
- **The client writes `?` for characters that its character set doesn't have.** Add `--default-character-set=utf8mb4` if your terminal isn't UTF-8.

### Binary logs and relay logs

```python
for r in sources.binlog("binlog.000001"):  # a relay log works the same way
    if isinstance(r, sources.Statement):
        options = {"ansi_quotes": r.ansi_quotes, "backslash_escapes": r.backslash_escapes}
        print(r.time, r.gtid, r.db, parsersql.parse(r.sql, dialect="mysql", partial=True, **options).type)
    else:  # sources.RowChange
        print(r.time, r.gtid, r.action, r.db, r.table, len(r.rows), "rows")
```

It reads the file itself, so no other program is needed, and checks every checksum.

- **Row-based logging stores changed rows, not SQL.** The SQL is there only if `binlog_rows_query_log_events` was on (MariaDB: `binlog_annotate_row_events`). Then it
  comes as a `Statement` with `row_based=True`, and again as `sql` on each `RowChange`. Without it, `RowChange.sql` is `None`. In our test, MariaDB's relay log didn't have it.
- **`rows` holds the real values.** They stay out of the `repr`, but not out of `rows`. Each row is `(before, after)`, with column numbers from 0 as keys.
- **Column names** need `binlog_row_metadata=FULL`. MySQL 5.6, 5.7 and MariaDB's default don't log whether a number is unsigned: then `unsigned` is `None`, and a
  large unsigned number comes out negative.
- **Values:** text and binary columns are `bytes`, because the character set isn't decoded. Dates and times are text, as MySQL prints them, and a `timestamp` is in UTC. `enum` and
  `set` are numbers. A JSON column is Python data, or `PartialJson` with `binlog_row_value_options=PARTIAL_JSON`.
- **Values that a statement takes from elsewhere aren't given:** user variables, `LAST_INSERT_ID()`, `RAND()`, and the data of `LOAD DATA`.
- **Compressed transactions** (`binlog_transaction_compression`) need `pip install "parsersql-python[zstd]"`, or Python 3.14. **Encrypted logs** can't be read.
- A log that the server is writing can end in the middle of an event. You get everything before it, and then `SourceError`.

One core read about 46,000 records a second from a row-based log of MySQL 8.4.

### Every event of a binary log

`sources.binlog` leaves out what isn't a statement or a row change. `sources.binlog_events` gives every event, with its header. It is new in 0.2.0.

```python
for e in sources.binlog_events("binlog.000001"):
    print(e.position, e.size, e.type, e.gtid)
    if isinstance(e.record, sources.Rotate):
        print("goes on in", e.record.file)

# Start again at the first event of a transaction
for e in sources.binlog_events("binlog.000001", start=1659):
    ...
```

- **`type`** is the server's name for the event, such as `GTID`, `QUERY`, `TABLE_MAP`, `WRITE_ROWS`, `XID` or `ROTATE`. MariaDB's names can differ: `ANNOTATE_ROWS` is its
  `ROWS_QUERY`. `type_code` is the number in the file.
- **`record`** is the `Statement` or `RowChange` that `binlog` gives, a `LogFormat`, a `Rotate`, or `None`. `body` has the bytes of the event.
- **`record` and `body` hold real values.** They are for you to read, not to log. The `repr` leaves the values out.
- **An unknown event doesn't stop it.** It comes as `UNKNOWN_` and its number, with `record=None`. An `INCIDENT` means that the server lost events. `binlog` stops at both, because
  a change could be missing. Damage and encryption stop both of them.
- **`position`** is in this file. `end_position` is what the server wrote: in a relay log it is about the source's log.
- **A compressed transaction** comes first as `TRANSACTION_PAYLOAD`, then as the events inside it, with `compressed=True`. They have the `position` of the transaction, and 0 as
  `end_position`.
- **`start` has to be the first event of a transaction,** because row changes need the description of their table. A place where no event starts is a `SourceError`. The end of
  the file is fine, and gives nothing until the server writes more.
- **Memory:** it holds one event at a time, but a compressed transaction whole.

## Errors you will meet

| You run | You get | Because |
|---|---|---|
| `parse("SELEC 1", ...)` | `ParseError: SQL not understood at byte 6` | ParserSQL says OK to this. We don't |
| `parse("SELECT 1; DROP TABLE t", ...)` | `ParseError` | one statement at a time |
| `parse("SHOW TABLES", ...)` | `ParseError` | ParserSQL recognizes it, but doesn't read all of it. `partial=True` gives `type` and `complete=False` |
| `parse("COMMIT", ...).to_dict()` | `UnsupportedError` | it was read, but there is no tree. `root` is `None` |
| `parse` on a very large `INSERT` | `LimitError` | the default limit is 4 MB of parser memory. Pass `max_memory=` |

An error never contains the SQL, because SQL can hold passwords. All of them are `ParserSQLError`, which is a `ValueError`.

## Before you export digests

A digest hides values, also in a query that was cut off in the middle of a string, and in `SET PASSWORD`, `CREATE USER` and `CHANGE REPLICATION SOURCE`. **It doesn't hide**:

- optimizer hints, `/*+ ... */`
- file names in `LOAD DATA`
- the values of an `enum` or `set` column
- anything in a table, column or variable name

## Good to know

- **A query that was cut off can still parse.** `SELECT a FROM users WH` is valid SQL, with `WH` as an alias. Only the source knows: check `entry.truncated`.
- **Don't mix digests from the two methods.** They write the same query differently. To count queries, use `method="tokens"` for all of them.
- **`parse()` is for queries, `CREATE TABLE` and `ALTER TABLE`.** ParserSQL 1.2.0 doesn't fully read `SHOW`, `GRANT`, `CREATE USER`, `CREATE VIEW`, `CREATE INDEX`,
  `DROP TABLE a, b`, `ROLLBACK TO`, `LOCK TABLES`, `KILL`, `FLUSH` and others, nor `SELECT @a := 5` and `SELECT N'y'`. Their digests are complete.
- **The word-by-word digest stops at the first `;`**, so for a procedure with a `BEGIN ... END` body it covers only the start, and says `complete=False`.
- **Store `parsersql.PARSERSQL_VERSION` with a stored hash**, and the dialect, `d.method` and any SQL mode options. ParserSQL changes its digests between releases, and
  each of the others can change the hash too. A new version doesn't change every hash, but check before you compare. The hash isn't the one in `stats_mysql_query_digest` or in
  `performance_schema`.
- **Executable comments aren't in the tree.** For `SELECT 1 /*!80000 + 1 */` the server adds 1. `has_executable_comments` is then true.
- **Values keep their SQL spelling.** `'it''s'` isn't decoded.
- **`json.dumps` can hit Python's recursion limit** on a very deep `to_dict()`.

## Build it

```bash
git clone --recurse-submodules https://github.com/nathacof/parsersql-python
cd parsersql-python
pip install .[test]
pytest
```

To check a change to the binary log reader, run `python tests/fuzz_binlog.py 60 1`. It damages the logs in `tests/data` at random.

To check a change to the C++ part, build it with sanitizers, and run the tests and the random input:

```bash
pip install --config-settings=cmake.define.PARSERSQL_SANITIZE=ON .[test]
export LD_PRELOAD="$(gcc -print-file-name=libasan.so) $(gcc -print-file-name=libubsan.so) $(gcc -print-file-name=libstdc++.so)" ASAN_OPTIONS=detect_leaks=0
pytest && python tests/fuzz.py 60 1
```

`tests/compare_original.py` compares this module with the original library on your own SQL files. `tools/make_samples.sh` and
`tools/make_binlog_samples.sh` make the files in `tests/data`.
Never put SQL from a real server in this repo. How to make a release is in [RELEASING.md](https://github.com/nathacof/parsersql-python/blob/main/RELEASING.md).

A weekly workflow opens an issue when ParserSQL has a new release. `python tools/check_upstream.py` looks right now, and only prints.
To move to a new release, check out its tag in `extern/ParserSQL`, change `PARSERSQL_VERSION` in `src/parsersql/_version.py`, run all of the above, and list the
digests that changed.

It needs Python 3.11 or later and a C++17 compiler. One package covers Python 3.12 and later. The tests run on every system that has a package, and the sanitizers on Linux.

## License

GPL version 3, the same as ParserSQL, which is inside the package. So are nanobind and robin-map, with the licenses in `licenses/`. A program that you give to others and that imports this module needs a compatible license.

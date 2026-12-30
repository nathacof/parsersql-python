"""Throw random input at the module. Meant for a build with sanitizers: see README.md.

Usage: python tests/fuzz.py <seconds> <seed>
"""

import random
import sys
import time

import parsersql

SEEDS = [
    "SELECT a, b AS c, COUNT(*) FROM d.t x LEFT JOIN u USING (id) WHERE a = 'it''s' AND b IN (1, 2.5, 0x4D) GROUP BY a HAVING c > 1 ORDER BY 1 DESC LIMIT 5, 10",
    "INSERT INTO t (a, b) VALUES (1, 'x\\'y'), (?, NULL) ON DUPLICATE KEY UPDATE a = VALUES(a)",
    "UPDATE t SET a = a + 1, b = CASE WHEN c THEN 'd' ELSE \"e\" END WHERE id = -5 LIMIT 1",
    "DELETE a FROM a JOIN b ON a.i = b.i WHERE b.x IS NOT NULL",
    "CREATE TABLE `t` (`id` bigint unsigned NOT NULL AUTO_INCREMENT, `e` enum('a','b') DEFAULT 'a', PRIMARY KEY (`id`), KEY k (`e`(2))) ENGINE=InnoDB PARTITION BY RANGE (id) (PARTITION p0 VALUES LESS THAN (5))",
    "ALTER TABLE t ADD COLUMN c int AFTER b, DROP INDEX k, ALGORITHM=INSTANT",
    "WITH RECURSIVE c AS (SELECT 1 n UNION ALL SELECT n + 1 FROM c WHERE n < 5) SELECT * FROM c",
    "SELECT /*+ BKA(t) */ 1 /*!80000 + 1 */ -- end\n",
    "CREATE PROCEDURE p(IN a int) BEGIN DECLARE x int; IF a > 1 THEN SELECT 1; END IF; END",
    "SET @@session.sql_mode = 'ANSI', @u := 5",
    "SELECT DISTINCT ON (a) a, sum(b) FILTER (WHERE c) OVER w FROM t WINDOW w AS (PARTITION BY d) FETCH FIRST 5 ROWS ONLY",
    "SELECT E'a\\nb', $$x$$, $q$y$q$, U&'\\0041', ARRAY[1,2][1], x::int[] FROM LATERAL (SELECT 1) z WHERE a ~* 'b'",
    "MERGE INTO t USING s ON t.i = s.i WHEN MATCHED THEN UPDATE SET a = 1 WHEN NOT MATCHED THEN INSERT VALUES (1)",
    "COPY t (a) FROM STDIN WITH (FORMAT csv)",
]
PIECES = [s.encode() for seed in SEEDS for s in seed.split(" ")] + [
    b"'",
    b'"',
    b"`",
    b"\\",
    b"/*",
    b"*/",
    b"--",
    b"#",
    b"(",
    b")",
    b"((((((((",
    b";",
    b"$$",
    b"\x00",
    b"\xff",
    b"@",
    b"?",
    b",",
    b".",
    b"N'",
    b"/*!",
    b"/*M!",
    b"0x",
    b"1e",
    b"\n",
]


def mutate(rng: random.Random) -> bytes:
    text = bytearray(rng.choice(SEEDS).encode())
    for _ in range(rng.randint(0, 6)):
        at = rng.randint(0, len(text))
        kind = rng.randrange(6)
        if kind == 0:
            del text[at : at + rng.randint(1, 12)]
        elif kind == 1:
            text[at:at] = rng.choice(PIECES)
        elif kind == 2:
            text[at:at] = b" " + rng.choice(PIECES) + b" "
        elif kind == 3 and text:
            text[at % len(text)] = rng.randrange(256)
        elif kind == 4:
            del text[at:]
        else:
            text[at:at] = text[: rng.randint(0, 80)] * rng.randint(1, 3)
    return bytes(text)


def check(sql: bytes, rng: random.Random) -> None:
    dialect = rng.choice(["mysql", "postgresql"])
    options = {}
    if dialect == "mysql":
        options = {"ansi_quotes": rng.random() < 0.2, "backslash_escapes": rng.random() < 0.8}
    options["max_memory"] = rng.choice([4096, 20_000, 4 << 20])
    try:
        statement = parsersql.parse(sql, dialect=dialect, partial=True, **options)
        nodes = [] if statement.root is None else list(statement.walk())
        rest = statement.remaining
        assert rest is None or sql.endswith(rest.encode("utf-8", "surrogateescape"))
        del statement
        for node in rng.sample(nodes, min(5, len(nodes))):
            node.value, node.source, node.flags, repr(node)
            node.sql()
        if nodes:
            nodes[0].to_dict()
    except (parsersql.LimitError, parsersql._core.OutputLimitError):
        pass
    for method in ("auto", "tokens"):
        try:
            result = parsersql.digest(sql, dialect=dialect, method=method, **options)
            assert (
                result.text
                or not result.complete
                or not sql.strip(b"; \t\r\n\f\v")
                or b"/*" in sql
                or b"--" in sql
                or b"#" in sql
            ), sql
        except (parsersql.LimitError, parsersql.UnsupportedError):
            pass


def main() -> None:
    seconds, seed = float(sys.argv[1]), int(sys.argv[2])
    rng = random.Random(seed)
    end, count = time.monotonic() + seconds, 0
    while time.monotonic() < end:
        sql = mutate(rng)
        with open(f"/tmp/fuzz-last-{seed}.bin", "wb") as last:
            last.write(sql)
        for _ in range(3):
            check(sql, rng)
        count += 1
    print(f"seed {seed}: {count} inputs, no failure")


main()

"""Run SQL files through this module and through the original library, and compare.

Not a pytest test: it needs a compiler and SQL files with one statement a line.
Usage: python tests/compare_original.py <mysql|postgresql> <file.sql>...
"""

import re
import subprocess
import sys
import tempfile
from pathlib import Path

import parsersql

ROOT = Path(__file__).resolve().parent.parent
LIB = ROOT / "extern" / "ParserSQL"


def type_numbers() -> dict[int, str]:
    header = (LIB / "include/sql_parser/common.h").read_text()
    body = re.search(r"enum class StmtType[^{]*\{(.*?)\n\};", header, re.DOTALL).group(1)
    names = [part.split("=")[0].strip() for part in re.sub(r"//[^\n]*", "", body).split(",")]
    plain = {"DELETE_STMT": "DELETE", "DO_STMT": "DO"}
    return {number: plain.get(name, name) for number, name in enumerate(filter(None, names))}


def main() -> int:
    dialect, files = sys.argv[1], sys.argv[2:]
    lines = {line for name in files for line in Path(name).read_bytes().splitlines() if line.strip()}
    statements = sorted(lines)
    with tempfile.TemporaryDirectory() as folder:
        program = Path(folder) / "original"
        sources = [
            str(ROOT / "tools/original.cpp"),
            *map(str, sorted((LIB / "src/sql_parser").glob("*.cpp"))),
        ]
        subprocess.run(
            ["g++", "-std=c++17", "-O1", f"-I{LIB}/include", *sources, "-o", str(program)], check=True
        )
        output = subprocess.run(
            [program, dialect],
            input=b"\n".join(s.hex().encode() for s in statements) + b"\n",
            capture_output=True,
            check=True,
        ).stdout.decode()
    names = type_numbers()
    rows = output.splitlines()
    assert len(rows) == len(statements)
    different = complete = trees = 0
    for sql, row in zip(statements, rows):
        done, number, text, tree_hash, errors, words_hash = row.split(" ")
        ours = parsersql.parse(sql, dialect=dialect, partial=True)
        problems = []
        # Ours also accepts spare semicolons at the end.
        if ours.complete != (done == "1") and not sql.rstrip().endswith(b";"):
            problems.append("complete")
        if ours.type != names[int(number)]:
            problems.append("type")
        if done == "1":
            complete += 1
            if text != "-":
                trees += 1
                if ours.sql().encode("utf-8", "surrogateescape").hex() != text:
                    problems.append("text")
                if parsersql.digest(sql, dialect=dialect).hash != int(tree_hash):
                    problems.append("tree hash")
        # Ours stops before an unfinished string, on purpose.
        if errors == "0" and parsersql.digest(sql, dialect=dialect, method="tokens").hash != int(words_hash):
            problems.append("words hash")
        if problems:
            different += 1
            if different <= 10:
                print(problems, sql[:100])
    print(
        f"{dialect}: {len(statements)} statements, {complete} complete, {trees} with a tree, {different} different"
    )
    return 1 if different else 0


if __name__ == "__main__":
    sys.exit(main())

"""Write C++ functions that turn the library's enums into names.

Usage: gen_names.py <common.h> <output>
"""

import re
import sys


def names(header: str, enum: str) -> list[str]:
    found = re.search(r"enum class " + enum + r"\b[^{]*\{(.*?)\n\};", header, re.DOTALL)
    if not found:
        raise SystemExit(f"{enum} not found: the library's header has changed")
    body = re.sub(r"//[^\n]*|/\*.*?\*/", "", found.group(1), flags=re.DOTALL)
    result = [item.split("=")[0].strip() for item in body.split(",") if item.strip()]
    if not all(re.fullmatch(r"[A-Z][A-Z0-9_]*", name) for name in result):
        raise SystemExit(f"{enum} has an entry this script can't read")
    return result


# The library adds _STMT to these two because the plain word is taken in C++.
PLAIN = {"DELETE_STMT": "DELETE", "DO_STMT": "DO"}


def public(name: str) -> str:
    return PLAIN.get(name, name.removeprefix("NODE_"))


def main() -> None:
    with open(sys.argv[1], encoding="utf-8") as file:
        header = file.read()
    with open(sys.argv[2], "w", encoding="utf-8") as out:
        for enum in ("NodeType", "StmtType"):
            out.write(f"static const char* name_of(sql_parser::{enum} value) {{\n  switch (value) {{\n")
            out.writelines(
                f'    case sql_parser::{enum}::{name}: return "{public(name)}";\n'
                for name in names(header, enum)
            )
            out.write('  }\n  return "UNKNOWN";\n}\n')


main()

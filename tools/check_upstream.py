"""Look for a ParserSQL release newer than the one in extern/ParserSQL.

Without options it prints what it found, and asks GitHub for nothing but the tags.

Exit code 0: it knows the answer, and did what was asked. 1: it couldn't find out, or something doesn't match.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUBMODULE = "extern/ParserSQL"
VERSION_FILE = ROOT / "src/parsersql/_version.py"
RELEASE = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
# Anybody can open an issue in a public repo, so only the workflow's own issues count.
BOT = "github-actions[bot]"

BODY = """\
ParserSQL {newest} is out. This module has {pinned}.

Releases since then: {releases}

What changed: {url}/compare/{pinned}...{newest}

**Digests can change**, so hashes stored with the old version may not match new ones.

- [ ] Check out the tag in `extern/ParserSQL`, and change `PARSERSQL_VERSION` in `src/parsersql/_version.py`
- [ ] Add tests for what changed
- [ ] Run the tests, the sanitizer build, both `fuzz` scripts and `tests/compare_original.py`
- [ ] List the digests that changed in `CHANGELOG.md`
- [ ] Update what the README says about this ParserSQL version
- [ ] Release it as in `RELEASING.md`

To skip this release, close the issue. It isn't opened again, and the next release gets its own.

{marker}
"""


class CheckError(Exception):
    """The check can't give a trustworthy answer."""


def run_command(command: list[str]) -> str:
    done = subprocess.run(command, cwd=ROOT, check=True, capture_output=True, encoding="utf-8", timeout=120)
    return done.stdout


def number(tag: str) -> tuple[int, ...]:
    return tuple(int(part) for part in tag.removeprefix("v").split("."))


def marker(tag: str) -> str:
    return f"<!-- parsersql-release: {tag} -->"


def version_in_module() -> str:
    found = re.search(r'^PARSERSQL_VERSION = "(.+)"$', VERSION_FILE.read_text(encoding="utf-8"), re.MULTILINE)
    if not found:
        raise CheckError(f"PARSERSQL_VERSION not found in {VERSION_FILE.name}")
    return found.group(1)


def pinned_commit(run) -> str:
    fields = run(["git", "ls-tree", "HEAD", SUBMODULE]).split()
    if fields[:2] != ["160000", "commit"]:
        raise CheckError(f"no submodule at {SUBMODULE}")
    return fields[2]


def release_tags(run, url: str) -> dict[str, str]:
    """Each release and its commit. An annotated tag has a second line, ending in ^{}, with the commit."""
    tags = {}
    followed = {}
    for line in run(["git", "ls-remote", "--tags", url]).splitlines():
        commit, _, ref = line.partition("\t")
        name = ref.removeprefix("refs/tags/")
        target = followed if name.endswith("^{}") else tags
        name = name.removesuffix("^{}")
        if RELEASE.fullmatch(name):
            target[name] = commit
    if not tags:
        raise CheckError(f"no release tags at {url}")
    return tags | followed


def pinned_release(tags: dict[str, str], commit: str) -> str:
    names = [name for name, target in tags.items() if target == commit]
    if not names:
        raise CheckError(f"the pinned commit {commit} isn't a release. Was the tag moved?")
    return max(names, key=number)


def issue_exists(run, repo: str, tag: str) -> bool:
    fields = '{login: .user.login, pull_request: has("pull_request"), body: .body}'
    path = f"repos/{repo}/issues?state=all&per_page=100"
    for line in run(["gh", "api", "--paginate", path, "--jq", f".[] | {fields}"]).splitlines():
        issue = json.loads(line)
        if issue["login"] == BOT and not issue["pull_request"] and marker(tag) in (issue["body"] or ""):
            return True
    return False


def open_issue(run, repo: str, title: str, body: str) -> str:
    path = f"repos/{repo}/issues"
    fields = ["-f", f"title={title}", "-f", f"body={body}"]
    return run(["gh", "api", "--method", "POST", path, *fields, "--jq", ".html_url"]).strip()


def check(options: argparse.Namespace, run, repo: str | None, version: str | None) -> None:
    url = run(["git", "config", "-f", ".gitmodules", f"submodule.{SUBMODULE}.url"]).strip()
    tags = release_tags(run, url)
    pinned = options.pretend_pin or pinned_release(tags, pinned_commit(run))
    if pinned not in tags:
        raise CheckError(f"{pinned} isn't a release at {url}")
    version = version or version_in_module()
    if not options.pretend_pin and pinned != f"v{version}":
        raise CheckError(f"PARSERSQL_VERSION is {version}, but {SUBMODULE} is at {pinned}")
    if options.check_version:
        print(f"PARSERSQL_VERSION matches the submodule: {version}")
        return

    newer = sorted((name for name in tags if number(name) > number(pinned)), key=number)
    if not newer:
        print(f"up to date: {pinned} is the newest release")
        return
    newest = newer[-1]
    title = f"ParserSQL {newest[1:]} is out, and we have {pinned[1:]}"
    body = BODY.format(
        newest=newest, pinned=pinned, releases=", ".join(newer), url=url, marker=marker(newest)
    )
    if not options.open_issue:
        print(f"{title}\n\n{body}")
        return
    if not repo:
        raise CheckError("GITHUB_REPOSITORY isn't set, so there is nowhere to open an issue")
    if issue_exists(run, repo, newest):
        print(f"{title}. There is an issue for it already")
        return
    print(f"{title}. Opened {open_issue(run, repo, title, body)}")


def main(
    arguments: list[str], *, run=run_command, repo: str | None = None, version: str | None = None
) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--open-issue", action="store_true", help="open an issue, unless there is one")
    action.add_argument("--check-version", action="store_true", help="only compare PARSERSQL_VERSION")
    action.add_argument("--pretend-pin", metavar="TAG", help="print what it would say if we had TAG")
    options = parser.parse_args(arguments)
    try:
        check(options, run, repo, version)
    except CheckError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(f"error: {error.cmd[0]} failed: {(error.stderr or '').strip()}", file=sys.stderr)
        return 1
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], repo=os.environ.get("GITHUB_REPOSITORY")))

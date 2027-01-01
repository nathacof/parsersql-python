"""The weekly check for a new ParserSQL release. git and GitHub are stand-ins here, so nothing leaves the computer."""

import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

import parsersql

ROOT = Path(__file__).resolve().parent.parent
BOT = "github-actions[bot]"
PIN = "a" * 40
OLDER = "b" * 40
NEWER = "c" * 40
TAG_OBJECT = "d" * 40
TAGS = {"v1.1.1": OLDER, "v1.2.0": PIN}


def load():
    spec = importlib.util.spec_from_file_location("check_upstream", ROOT / "tools/check_upstream.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load()


class World:
    """What git and GitHub would answer, and every command that was asked."""

    def __init__(self, tags=None, pin=PIN, issues=(), version="1.2.0", broken=None):
        tags = TAGS if tags is None else tags
        self.tag_lines = "".join(f"{commit}\trefs/tags/{name}\n" for name, commit in tags.items())
        self.pin, self.issues, self.version, self.broken = pin, issues, version, broken
        self.commands = []

    def run(self, command):
        self.commands.append(command)
        line = " ".join(command)
        if self.broken and self.broken in line:
            raise subprocess.CalledProcessError(128, command, stderr="could not resolve host")
        if "ls-tree" in line:
            return f"160000 commit {self.pin}\textern/ParserSQL\n" if self.pin else ""
        if "config" in line:
            return "https://github.com/ProxySQL/ParserSQL\n"
        if "ls-remote" in line:
            return self.tag_lines
        if "--method POST" in line:
            return "https://github.com/someone/somewhere/issues/9\n"
        if "issues?" in line:
            return "".join(json.dumps(issue) + "\n" for issue in self.issues)
        raise AssertionError(f"unexpected command: {line}")

    def main(self, *arguments):
        return check.main(list(arguments), run=self.run, repo="someone/somewhere", version=self.version)

    @property
    def opened(self):
        return [command for command in self.commands if "POST" in command]


def issue(tag, login=BOT, pull_request=False):
    return {"login": login, "pull_request": pull_request, "body": f"text\n\n{check.marker(tag)}\n"}


def newer(*names):
    return TAGS | dict.fromkeys(names, NEWER)


def field(command, name):
    return next(part for part in command if part.startswith(f"{name}=")).removeprefix(f"{name}=")


# It must never say "up to date" when it doesn't know.


@pytest.mark.parametrize("broken", ["ls-tree", "config", "ls-remote"])
def test_a_failing_git_command_fails_the_run(broken, capsys):
    world = World(broken=broken)
    assert world.main("--open-issue") == 1, "a git error must fail the run"
    output = capsys.readouterr()
    assert "up to date" not in output.out
    assert "could not resolve host" in output.err, "the reason is shown"
    assert not world.opened


def test_github_failing_to_list_issues_opens_nothing(capsys):
    world = World(newer("v1.3.0"), broken="issues?")
    assert world.main("--open-issue") == 1, "without the list it can't know if the issue exists"
    assert not world.opened
    assert capsys.readouterr().err


def test_github_refusing_the_issue_fails_the_run():
    assert World(newer("v1.3.0"), broken="POST").main("--open-issue") == 1


@pytest.mark.parametrize("tags", [{}, {"nightly": PIN}, {"v1.3.0-rc1": PIN}])
def test_no_release_tags_fails_the_run(tags, capsys):
    assert World(tags).main() == 1, "an empty list means a problem, not 'nothing new'"
    assert "no release tags" in capsys.readouterr().err


def test_a_pin_that_is_not_a_release_fails_the_run(capsys):
    assert World(pin="e" * 40).main("--open-issue") == 1, "a moved tag or a commit between releases"
    assert "isn't a release" in capsys.readouterr().err


def test_a_missing_submodule_fails_the_run(capsys):
    assert World(pin="").main() == 1
    assert "no submodule" in capsys.readouterr().err


@pytest.mark.parametrize("arguments", [[], ["--open-issue"], ["--check-version"]])
def test_a_wrong_version_constant_fails_the_run(arguments, capsys):
    world = World(newer("v1.3.0"), version="1.1.1")
    assert world.main(*arguments) == 1, "stored hashes would name the wrong ParserSQL"
    assert "PARSERSQL_VERSION" in capsys.readouterr().err
    assert not world.opened


# Which tags count.


@pytest.mark.parametrize(
    "name",
    [
        "v1.3.0-rc1",
        "v1.3",
        "1.3.0",
        "v1.3.0.1",
        "v01.3.0",
        "v1.3.0$(touch hacked)",
        "v1.3.0;ls",
        "v\u0661.3.0",
        "v1\u0661.3.0",
        "v1.3\u0661.0",
        "v1.3.1\u0661",
        "release/v1.3.0",
    ],
)
def test_other_tags_are_ignored(name, capsys):
    world = World(newer(name))
    assert world.main("--open-issue") == 0
    assert "up to date" in capsys.readouterr().out
    assert not world.opened


def test_versions_are_compared_as_numbers():
    tags = {"v1.0.9": PIN, "v1.0.10": NEWER, "v1.0.8": OLDER}
    world = World(tags, version="1.0.9")
    assert world.main("--open-issue") == 0
    assert "1.0.10" in field(world.opened[0], "title"), "as text, v1.0.10 comes before v1.0.9"


def test_an_older_tag_made_later_is_not_new(capsys):
    assert World(newer("v1.1.2")).main("--open-issue") == 0
    assert "up to date" in capsys.readouterr().out


def test_annotated_tags_are_followed_to_their_commit():
    tags = {"v1.2.0": TAG_OBJECT, "v1.2.0^{}": PIN}
    assert World(tags).main() == 0, "the pin is the commit, not the tag object"


# The issue.


def test_a_new_release_opens_one_issue_with_every_release_in_it():
    world = World(newer("v1.2.1", "v1.2.2", "v1.3.0"))
    assert world.main("--open-issue") == 0
    assert len(world.opened) == 1, "three releases, one issue"
    command = world.opened[0]
    assert "repos/someone/somewhere/issues" in command
    body = field(command, "body")
    assert field(command, "title") == "ParserSQL 1.3.0 is out, and we have 1.2.0"
    assert all(name in body for name in ("v1.2.1", "v1.2.2", "v1.3.0")), (
        "it lists every release since the pin"
    )
    assert "compare/v1.2.0...v1.3.0" in body
    assert check.marker("v1.3.0") in body, "the marker stops a second issue"
    assert "@" not in body, "it must not notify anybody"


@pytest.mark.parametrize("arguments", [[], ["--pretend-pin", "v1.1.1"]])
def test_without_the_option_it_only_prints(arguments, capsys):
    world = World(newer("v1.3.0"))
    assert world.main(*arguments) == 0
    assert "ParserSQL 1.3.0 is out" in capsys.readouterr().out
    assert not any("gh" in command for command in world.commands), "GitHub isn't asked at all"


def test_a_pretended_pin_never_opens_an_issue():
    with pytest.raises(SystemExit):
        World().main("--pretend-pin", "v1.1.1", "--open-issue")


def test_an_unknown_pretended_pin_is_an_error():
    assert World().main("--pretend-pin", "v9.9.9") == 1


def test_an_existing_issue_is_not_opened_again():
    world = World(newer("v1.3.0"), issues=[issue("v1.2.1"), issue("v1.3.0")])
    assert world.main("--open-issue") == 0
    assert not world.opened
    assert any("state=all" in part for command in world.commands for part in command), "closed means no"


@pytest.mark.parametrize(
    "other",
    [
        issue("v1.3.0", login="stranger"),
        issue("v1.3.0", pull_request=True),
        issue("v1.3.01"),
        {"login": BOT, "pull_request": False, "body": None},
    ],
)
def test_only_our_own_issue_for_that_release_counts(other):
    world = World(newer("v1.3.0"), issues=[other])
    assert world.main("--open-issue") == 0
    assert len(world.opened) == 1, "nobody else can hide a release"


def test_opening_an_issue_needs_the_repo():
    world = World(newer("v1.3.0"))
    arguments = {"run": world.run, "repo": None, "version": "1.2.0"}
    assert check.main(["--open-issue"], **arguments) == 1
    assert not world.opened


def test_commands_never_go_through_a_shell():
    assert "shell=" not in (ROOT / "tools/check_upstream.py").read_text(encoding="utf-8")


# The versions in the module.


def test_the_module_has_both_versions():
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert parsersql.__version__ == re.search(r'^version = "(.+)"', project, re.MULTILINE).group(1)
    assert re.fullmatch(r"\d+\.\d+\.\d+", parsersql.PARSERSQL_VERSION)
    assert parsersql.PARSERSQL_VERSION == check.version_in_module(), "the script reads the same constant"
    assert "PARSERSQL_VERSION" in parsersql.__all__

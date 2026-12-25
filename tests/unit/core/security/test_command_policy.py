"""Which forms of an allowlisted command the guided tier allows."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from hachi.core.security import PermissionGate, generate_permissions_og


def _gate(tmp_path: Path, tier: str = "guided") -> PermissionGate:
    """Return a gate that lists npm and npx too, as the files from before 0.4.1 do."""
    permissions = tmp_path / "device-permissions.og"
    content = generate_permissions_og(tier, custom_paths=[str(tmp_path)])
    content = re.sub(r"(?m)^(allowed_commands=[^*\n]+)$", r"\1, npm, npx", content)
    permissions.write_text(content, encoding="utf-8")
    return PermissionGate(permissions)


BLOCKED = [
    # npm and npx run package scripts, under many names.
    "npm",
    "npm run build",
    "npm ci",
    "npm rebuild",
    "npm install-test",
    "npm it",
    "npm link",
    "npm publish",
    "npm audit fix",
    "npm config set script-shell x",
    "npm help ls",
    "npm docs left-pad",
    "npm view",
    "npm view --json true",
    "npm view user/repo",
    "npm view ./folder",
    "npm view git+https://example.invalid/x.git",
    "npm ls --prefix=/elsewhere",
    "npm --userconfig=x ls",
    "npx cowsay hi",
    "npx",
    "NPM run build",
    "npm.cmd run build",
    "npx.cmd cowsay",
    # pip builds packages, and some options run or write files.
    "pip download x",
    "pip wheel .",
    "pip --python=./x list",
    "pip --pyth=./x list",
    "pip list --log=out.txt",
    "pip freeze -r private.txt",
    "pip config edit",
    "pip3.11 download x",
    # Git options are matched in full, because Git also accepts a prefix.
    "git",
    "git push",
    "git pull",
    "git clone https://example.invalid/x.git",
    "git fetch",
    "git unknown-alias",
    "git STATUS",
    "git help status",
    "git log --help",
    "git --exec-path=. status",
    "git --git-dir=x status",
    "git log --ext-diff",
    "git log --ext",
    "git diff --outp=x",
    "git diff --no-index a b",
    "git show --textconv",
    "git grep -Oless x",
    "git grep -nOless x",
    "git grep --recurse-submodules x",
    "git commit -F message.txt",
    "git commit -m x -F message.txt",
    "git commit -qFmessage.txt",
    "git commit --template=x",
    "git commit -m -- --file=message.txt --file=x",
    "git add -p",
    "git add --chmod=+x script",
    "git checkout main",
    "git checkout -b topic main",
    "git checkout -- notes.txt",
    "git switch main",
    "git restore notes.txt",
    "git restore notes.txt -- --staged",
    "git reset --hard",
    "git clean -fd",
    "git branch -D topic",
    "git tag -d v1",
    "git stash",
    "git stash pop",
    "git stash -q list",
    "git remote add origin x",
    "git remote -v show origin",
    "git reflog expire --all",
    "git.exe push",
    # find and tree can write and delete.
    "find . -delete",
    "find . -fprint out",
    "find . -fprintf out x",
    "find . -files0-from list",
    "find -L .",
    "tree -o out",
    "tree -ao out",
    "tree --fromfile list",
]

ALLOWED = [
    "npm --version",
    "npm -v",
    "npm ls",
    "npm ls --depth=0 --json",
    "npm list left-pad",
    "npm outdated",
    "npm view left-pad",
    "npm view @scope/left-pad@1.x versions --json",
    "npm explain left-pad",
    "npx --version",
    "pip --version",
    "pip list --outdated",
    "pip3 show -f requests",
    "pip freeze --local",
    "pip check",
    "git --version",
    "git status -sb",
    "git status --porcelain=v2 --branch",
    "git log --oneline --graph --all -20",
    "git log -p -U5 -S needle -- notes.txt",
    "git log --since='2 weeks ago' --author=me",
    "git diff --stat main..HEAD",
    "git diff -w --cached notes.txt",
    "git show HEAD:notes.txt",
    "git branch",
    "git branch -a",
    "git branch topic",
    "git branch -m old new",
    "git add .",
    "git add -A",
    "git commit -m message",
    "git commit -am message",
    "git commit -m '--file=x is only text here'",
    "git commit --message '- a bullet'",
    "git commit --amend --no-edit",
    "git checkout -b topic",
    "git switch --create topic",
    "git restore --staged notes.txt",
    "git tag -a v1 -m 'First release'",
    "git stash list",
    "git stash show -p",
    "git remote",
    "git remote get-url origin",
    "git reflog",
    "git grep -n -i needle",
    "git grep -e -needle",
    "git blame -L 1,5 notes.txt",
    "git init",
    "git init -b main",
    "find",
    "find . -name '*.py' -not -path './x/*' -print0",
    "find . -type f -mtime -7 -size +10k -perm -644",
    "tree -a -L 2 --dirsfirst",
    "ls -la",
    "cat notes.txt",
    "head -n 5 notes.txt",
    "echo --delete",
    "ping -c 1 localhost",
    "whoami",
]


@pytest.mark.parametrize("command", BLOCKED)
def test_guided_tier_blocks_forms_that_can_run_code(tmp_path: Path, command: str) -> None:
    """BB-1345: an allowlisted name doesn't make every form of the command safe."""
    result = _gate(tmp_path).check_command(command)
    assert result.allowed is False
    assert "blocked" in result.reason


@pytest.mark.parametrize("command", ALLOWED)
def test_guided_tier_allows_everyday_forms(tmp_path: Path, command: str) -> None:
    result = _gate(tmp_path).check_command(command)
    assert result.allowed is True, result.reason


@pytest.mark.parametrize("command", ["npm run build", "npx cowsay", "git push", "find . -delete"])
def test_unrestricted_tier_allows_every_form(tmp_path: Path, command: str) -> None:
    assert _gate(tmp_path, "unrestricted").check_command(command).allowed is True


def test_sandbox_tier_with_a_terminal_uses_the_same_rules(tmp_path: Path) -> None:
    permissions = tmp_path / "device-permissions.og"
    content = generate_permissions_og("guided").replace("tier=guided", "tier=sandbox")
    permissions.write_text(content, encoding="utf-8")
    gate = PermissionGate(permissions)
    assert gate.check_command("git status").allowed is True
    assert gate.check_command("npm run build").allowed is False


@pytest.mark.parametrize(
    "name", [".git/config", "sub/.git/hooks/pre-commit", ".GIT/config", ".git"]
)
def test_guided_tier_does_not_write_a_repository_s_own_data(tmp_path: Path, name: str) -> None:
    """BB-1345: a hook or a setting written there runs the next time Git does."""
    gate = _gate(tmp_path)
    assert gate.check_path(str(tmp_path / name), "write").allowed is False
    assert gate.check_path(str(tmp_path / name), "read").allowed is True


@pytest.mark.parametrize("name", [".gitignore", ".github/workflows/ci.yml", "git/config"])
def test_guided_tier_writes_files_with_similar_names(tmp_path: Path, name: str) -> None:
    assert _gate(tmp_path).check_path(str(tmp_path / name), "write").allowed is True


def test_unrestricted_tier_writes_a_repository_s_own_data(tmp_path: Path) -> None:
    gate = _gate(tmp_path, "unrestricted")
    assert gate.check_path(str(tmp_path / ".git" / "config"), "write").allowed is True

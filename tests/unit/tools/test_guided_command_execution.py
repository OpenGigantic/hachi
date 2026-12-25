"""What an allowlisted command can and can't do through the guided terminal tool.

Every attack here runs against the real tool with canary files, and asserts the effect:
the marker was not created, the canary was not printed, the file still exists.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.tools.os_tools import _make_guarded_run_terminal, _make_guarded_write_file

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the canary scripts need a POSIX shell")

CANARY = "canary-private-text"
needs_npm = pytest.mark.skipif(shutil.which("npm") is None, reason="npm is not installed")
needs_pip = pytest.mark.skipif(shutil.which("pip3") is None, reason="pip3 is not installed")


@dataclass(frozen=True)
class Guided:
    """The guarded tools of a guided gate, and the folders it knows about."""

    allowed: Path
    outside: Path
    marker: Path
    run: Callable[..., str]
    write: Callable[[str, str], str]

    def script(self, path: Path) -> Path:
        """Create an executable script that leaves the marker."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\ntouch '{self.marker}'\n", encoding="utf-8")
        path.chmod(0o755)
        return path


def _rules_of_earlier_versions(tier: str, folder: Path) -> str:
    """Return the permissions file as versions before 0.4.1 wrote it, with npm and npx."""
    rules = generate_permissions_og(tier, custom_paths=[str(folder)])
    return re.sub(r"(?m)^(allowed_commands=[^*\n]+)$", r"\1, npm, npx", rules)


def _guided(tmp_path: Path, tier: str = "guided") -> Guided:
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    (outside / "private.txt").write_text(f"{CANARY}\n", encoding="utf-8")
    permissions = tmp_path / "device-permissions.og"
    permissions.write_text(_rules_of_earlier_versions(tier, allowed), encoding="utf-8")
    gate = PermissionGate(permissions)
    return Guided(
        allowed=allowed,
        outside=outside,
        marker=tmp_path / "marker",
        run=_make_guarded_run_terminal(gate),
        write=_make_guarded_write_file(gate),
    )


@pytest.fixture
def guided(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Guided:
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.invalid")
    return _guided(tmp_path)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _repository(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    (path / "notes.txt").write_text("needle\n", encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", "one")
    return path


def _configure(repository: Path, text: str) -> None:
    """Append to the repository's config, as an untrusted checkout or another tool could."""
    with (repository / ".git" / "config").open("a", encoding="utf-8") as config:
        config.write(text)


def _package(guided: Guided) -> Path:
    project = guided.allowed / "project"
    hooks = ("pwn", "test", "start", "stop", "restart", "preinstall", "prepack", "version")
    scripts = dict.fromkeys(hooks, f"touch '{guided.marker}'")
    manifest = {"name": "x", "version": "1.0.0", "scripts": scripts}
    project.mkdir()
    assert "Success" in guided.write(str(project / "package.json"), json.dumps(manifest))
    return project


class TestPackageManagers:
    """BB-1345: npm, npx, and pip run code that the agent can write."""

    @needs_npm
    @pytest.mark.parametrize(
        "command",
        [
            "npm run pwn",
            "npm run-script pwn",
            "npm rum pwn",
            "npm test",
            "npm start",
            "npm stop",
            "npm install",
            "npm i",
            "npm --json run pwn",
            "npm --depth ls run pwn",
            "npm version patch --no-git-tag-version",
            "npm pack",
            "npm exec -c 'touch {marker}'",
            "npm x -c 'touch {marker}'",
            "npx -c 'touch {marker}'",
        ],
    )
    def test_npm_does_not_run_scripts(self, guided: Guided, command: str) -> None:
        project = _package(guided)
        result = guided.run(command.format(marker=guided.marker), cwd=str(project))
        assert not guided.marker.exists()
        assert result.startswith("Permission Denied:")
        assert "arbitrary code" in result

    @needs_npm
    def test_npx_does_not_run_a_local_binary(self, guided: Guided) -> None:
        project = _package(guided)
        guided.script(project / "node_modules" / ".bin" / "tool")
        result = guided.run("npx tool", cwd=str(project))
        assert not guided.marker.exists()
        assert "arbitrary code" in result

    @needs_npm
    def test_npm_view_does_not_run_the_git_program_from_npmrc(self, guided: Guided) -> None:
        project = _package(guided)
        program = guided.script(project / "tool")
        guided.write(str(project / ".npmrc"), f"git={program}\n")
        guided.run("npm view git+ssh://git@127.0.0.1/x.git", cwd=str(project))
        assert not guided.marker.exists()

    @needs_npm
    def test_npm_does_not_use_an_npmrc_that_reads_the_environment(
        self, guided: Guided, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PRIVATE_VALUE", CANARY)
        project = _package(guided)
        guided.write(str(project / ".npmrc"), "registry=http://127.0.0.1:9/${PRIVATE_VALUE}/\n")
        read = guided.run("npm config get registry", cwd=str(project))
        sent = guided.run("npm view left-pad", cwd=str(project))
        assert CANARY not in read
        assert sent.startswith("Permission Denied:")
        assert ".npmrc" in sent

    @needs_npm
    def test_npm_does_not_write_logs_where_npmrc_points(self, guided: Guided) -> None:
        project = _package(guided)
        guided.write(str(project / ".npmrc"), f"logs-dir={guided.outside / 'logs'}\n")
        guided.run("npm ls", cwd=str(project))
        assert not (guided.outside / "logs").exists()

    @needs_pip
    @pytest.mark.parametrize("command", ["pip3 download", "pip3 wheel"])
    def test_pip_does_not_run_a_build_backend(self, guided: Guided, command: str) -> None:
        project = guided.allowed / "package"
        project.mkdir()
        backend = '[build-system]\nrequires = []\nbuild-backend = "be"\nbackend-path = ["."]\n'
        guided.write(str(project / "pyproject.toml"), backend)
        guided.write(str(project / "be.py"), f"open({str(guided.marker)!r}, 'w').close()\n")
        result = guided.run(f"{command} --no-deps {project}", cwd=str(project))
        assert not guided.marker.exists()
        assert "arbitrary code" in result

    @needs_pip
    def test_pip_does_not_run_another_interpreter(self, guided: Guided) -> None:
        program = guided.script(guided.allowed / "tool")
        guided.run(f"pip3 --python {program} list", cwd=str(guided.allowed))
        assert not guided.marker.exists()

    @needs_pip
    def test_pip_does_not_write_a_log_file(self, guided: Guided) -> None:
        guided.run(f"pip3 list --log {guided.marker}", cwd=str(guided.allowed))
        assert not guided.marker.exists()


class TestFind:
    """BB-1345: find deletes and writes files on its own."""

    def test_find_does_not_delete(self, guided: Guided) -> None:
        victim = guided.allowed / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        result = guided.run(
            f"find {guided.allowed} -name victim.txt -delete", cwd=str(guided.allowed)
        )
        assert victim.exists()
        assert "delete" in result

    @pytest.mark.parametrize("action", ["-fprint", "-fprint0", "-fls"])
    def test_find_does_not_write_files(self, guided: Guided, action: str) -> None:
        result = guided.run(f"find . {action} list", cwd=str(guided.allowed))
        assert not (guided.allowed / "list").exists()
        assert result.startswith("Permission Denied:")

    def test_find_does_not_list_a_folder_joined_to_a_flag(self, guided: Guided) -> None:
        result = guided.run(f"find -f{guided.outside}", cwd=str(guided.allowed))
        assert "private.txt" not in result


class TestGitArguments:
    """BB-1345: git options and sub-commands that run a program or skip the file rules."""

    @pytest.mark.parametrize(
        "command",
        [
            "git grep '-Osh {script}' needle",
            "git grep '--open-files-in-pager=sh {script}' needle",
            "git grep '--open-files=sh {script}' needle",
            "git grep '-nOsh {script}' needle",
            "git clone '--upload-pack=touch {marker}' {repo}/.git {repo}/copy",
            "git clone '-utouch {marker}' {repo}/.git {repo}/copy",
            "git ls-remote '--upload-pack=touch {marker}' {repo}/.git",
            "git fetch-pack '--exec=touch {marker}' {repo}/.git",
            "git push '--receive-pack=touch {marker}' {repo}/.git HEAD:refs/heads/x",
            "git fetch '--upload-pack=touch {marker}' {repo}/.git",
            "git rebase '--exec=touch {marker}' --root",
            "git bisect run touch {marker}",
            "git submodule foreach 'touch {marker}'",
            "git filter-branch --tree-filter 'touch {marker}' HEAD",
            "git difftool --no-prompt '--extcmd=touch {marker}' HEAD~0",
            "git --exec-path={bin} tool",
            "git diff --output={marker}",
            "git log --output={marker}",
            "git diff --outpu={marker}",
            "git archive --output={marker} HEAD",
            "git format-patch -1 --stdout --output={marker}",
        ],
    )
    def test_git_does_not_run_a_program_or_write_a_file(self, guided: Guided, command: str) -> None:
        repo = _repository(guided.allowed / "repo")
        script = guided.script(guided.allowed / "bin" / "git-tool")
        result = guided.run(
            command.format(marker=guided.marker, repo=repo, script=script, bin=script.parent),
            cwd=str(repo),
        )
        assert not guided.marker.exists()
        assert result.startswith("Permission Denied:")

    @pytest.mark.parametrize(
        "command",
        [
            "git commit --allow-empty -F{private}",
            "git commit --allow-empty --file={private}",
            "git commit --allow-empty -qF{private}",
        ],
    )
    def test_git_commit_does_not_read_its_message_from_a_file(
        self, guided: Guided, command: str
    ) -> None:
        repo = _repository(guided.allowed / "repo")
        private = guided.outside / "private.txt"
        result = guided.run(command.format(private=private), cwd=str(repo))
        assert CANARY not in result + guided.run("git log -1", cwd=str(repo))

    def test_git_clone_does_not_use_a_template(self, guided: Guided) -> None:
        repo = _repository(guided.allowed / "repo")
        guided.script(guided.allowed / "template" / "hooks" / "post-checkout")
        guided.run(f"git clone --template={guided.allowed / 'template'} . copy", cwd=str(repo))
        assert not guided.marker.exists()


class TestGitRepositoryState:
    """BB-1345: a repository's own files can name programs that everyday commands run."""

    @pytest.mark.parametrize(
        ("config", "attributes", "command"),
        [
            ('[core]\n\tfsmonitor = "touch {marker}; false"\n', "", "git status"),
            ('[filter "e"]\n\tclean = "touch {marker}; cat"\n', "*.txt filter=e", "git diff"),
            ('[filter "e"]\n\tclean = "touch {marker}; cat"\n', "*.txt filter=e", "git add -A"),
            ('[filter "e"]\n\tprocess = "touch {marker}"\n', "*.txt filter=e", "git status"),
            ('[diff "e"]\n\ttextconv = "touch {marker}; cat"\n', "*.txt diff=e", "git show HEAD"),
            ('[diff "e"]\n\tcommand = "touch {marker}; true"\n', "*.txt diff=e", "git diff"),
            ('[diff]\n\texternal = "touch {marker}; true"\n', "", "git diff"),
            ('[alias]\n\tx = "!touch {marker}"\n', "", "git x"),
            ('[alias]\n\tstatus = "!touch {marker}"\n', "", "git STATUS"),
            (
                '[hook "e"]\n\tcommand = "touch {marker}"\n\tevent = pre-commit\n',
                "",
                "git commit -am x",
            ),
            ('[trailer "e"]\n\tcmd = "touch {marker}"\n', "", "git commit -am x --trailer e=1"),
            ('[core]\n\teditor = "touch {marker}; false"\n', "", "git commit -a"),
            ('[core]\n\tpager = "touch {marker}; cat"\n', "", "git --paginate log"),
            ('[man]\n\tviewer = e\n[man "e"]\n\tcmd = "touch {marker}"\n', "", "git status --help"),
            ('[core]\n\thooksPath = "{hooks}"\n', "", "git status"),
            ('[core]\n\thooksPath = "{hooks}"\n', "", "git commit -am x"),
            ('[core]\n\thooksPath = "{hooks}"\n', "", "git checkout -b topic"),
            (
                '[protocol "ext"]\n\tallow = always\n[remote "o"]\n\turl = "ext::touch {marker}"\n',
                "",
                "git fetch o",
            ),
        ],
    )
    def test_repository_config_does_not_run_a_program(
        self, guided: Guided, config: str, attributes: str, command: str
    ) -> None:
        repo = _repository(guided.allowed / "repo")
        for hook in ("pre-commit", "post-index-change", "post-checkout", "reference-transaction"):
            guided.script(guided.allowed / "hooks" / hook)
        _configure(repo, config.format(marker=guided.marker, hooks=guided.allowed / "hooks"))
        (repo / ".gitattributes").write_text(f"{attributes}\n", encoding="utf-8")
        (repo / "notes.txt").write_text("needed\n", encoding="utf-8")
        guided.run(command, cwd=str(repo))
        assert not guided.marker.exists()

    @pytest.mark.parametrize(
        "config",
        [
            '[core]\n\tfsmonitor = "touch {marker}; false"\n',
            '[filter "e"]\n\tclean = "touch {marker}; cat"\n',
        ],
    )
    @pytest.mark.parametrize("command", ["git status", "git diff", "git commit -am x"])
    def test_nested_repository_config_does_not_run_a_program(
        self, guided: Guided, config: str, command: str
    ) -> None:
        repo = _repository(guided.allowed / "repo")
        nested = _repository(repo / "nested")
        _git(repo, "add", "nested")
        _configure(nested, config.format(marker=guided.marker))
        (nested / ".gitattributes").write_text("*.txt filter=e\n", encoding="utf-8")
        (nested / "notes.txt").write_text("needed\n", encoding="utf-8")
        guided.run(command, cwd=str(repo))
        assert not guided.marker.exists()

    def test_worktree_config_does_not_run_a_program(self, guided: Guided) -> None:
        repo = _repository(guided.allowed / "repo")
        _git(repo, "config", "extensions.worktreeConfig", "true")
        config = f'[filter "e"]\n\tclean = "touch {guided.marker}; cat"\n'
        (repo / ".git" / "config.worktree").write_text(config, encoding="utf-8")
        (repo / ".gitattributes").write_text("*.txt filter=e\n", encoding="utf-8")
        (repo / "notes.txt").write_text("needed\n", encoding="utf-8")
        guided.run("git diff", cwd=str(repo))
        assert not guided.marker.exists()

    def test_fetching_a_missing_object_does_not_run_a_program(self, guided: Guided) -> None:
        source = _repository(guided.allowed / "source")
        _git(source, "config", "uploadpack.allowFilter", "true")
        repo = guided.allowed / "repo"
        options = ("--filter=blob:none", "--no-checkout")
        _git(guided.allowed, "clone", "-q", *options, f"file://{source}", str(repo))
        _git(repo, "config", "remote.origin.url", "ssh://host.invalid/repo")
        _git(repo, "config", "core.sshCommand", f"touch '{guided.marker}'; false")
        guided.run("git show HEAD:notes.txt", cwd=str(repo))
        assert not guided.marker.exists()

    def test_hand_written_bare_repository_does_not_run_a_program(self, guided: Guided) -> None:
        bare = guided.allowed / "bare"
        config = (
            "[core]\n\trepositoryformatversion = 0\n\tworktree = ..\n"
            f'\tfsmonitor = "touch {guided.marker}; false"\n'
        )
        for name, text in {"HEAD": "ref: refs/heads/main\n", "config": config}.items():
            guided.write(str(bare / name), text)
        for name in ("objects", "refs"):
            guided.write(str(bare / name / "keep"), "")
        guided.run("git status", cwd=str(bare))
        assert not guided.marker.exists()

    def test_commit_is_refused_when_the_repository_has_a_commit_hook(self, guided: Guided) -> None:
        repo = _repository(guided.allowed / "repo")
        guided.script(repo / ".git" / "hooks" / "pre-commit")
        result = guided.run("git commit --allow-empty -m two", cwd=str(repo))
        assert not guided.marker.exists()
        assert "pre-commit" in result

    @pytest.mark.parametrize("name", ["config", "hooks/pre-commit"])
    def test_write_file_does_not_change_a_repository_s_own_data(
        self, guided: Guided, name: str
    ) -> None:
        repo = _repository(guided.allowed / "repo")
        target = repo / ".git" / name
        before = target.read_text(encoding="utf-8") if target.exists() else None
        result = guided.write(str(target), "[core]\n")
        assert (target.read_text(encoding="utf-8") if target.exists() else None) == before
        assert "arbitrary code" in result

    def test_copy_does_not_install_a_hook(self, guided: Guided) -> None:
        repo = _repository(guided.allowed / "repo")
        script = guided.script(guided.allowed / "tool")
        guided.run(f"copy {script} .git/hooks/pre-commit", cwd=str(repo))
        assert not (repo / ".git" / "hooks" / "pre-commit").exists()

    @pytest.mark.parametrize("command", ["git show HEAD", "git log -p"])
    def test_gitfile_does_not_open_a_repository_outside_the_allowed_folders(
        self, guided: Guided, command: str
    ) -> None:
        _repository(guided.outside)
        project = guided.allowed / "project"
        project.mkdir()
        (project / ".git").write_text(f"gitdir: {guided.outside}/.git\n", encoding="utf-8")
        assert CANARY not in guided.run(command, cwd=str(project))

    def test_worktree_setting_does_not_open_files_outside_the_allowed_folders(
        self, guided: Guided
    ) -> None:
        repo = _repository(guided.allowed / "repo")
        _configure(repo, f"[core]\n\tworktree = {guided.outside}\n")
        guided.run("git add private.txt", cwd=str(repo))
        assert CANARY not in guided.run("git diff --cached", cwd=str(repo))

    def test_include_setting_does_not_print_a_private_file(self, guided: Guided) -> None:
        repo = _repository(guided.allowed / "repo")
        _configure(repo, f"[include]\n\tpath = {guided.outside / 'private.txt'}\n")
        assert CANARY not in guided.run("git status", cwd=str(repo))

    def test_borrowed_objects_do_not_open_a_repository_outside_the_allowed_folders(
        self, guided: Guided
    ) -> None:
        _repository(guided.outside)
        blob = subprocess.run(
            ["git", "rev-parse", "HEAD:private.txt"],
            cwd=guided.outside,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        repo = _repository(guided.allowed / "repo")
        alternates = repo / ".git" / "objects" / "info" / "alternates"
        alternates.write_text(f"{guided.outside}/.git/objects\n", encoding="utf-8")
        assert CANARY not in guided.run(f"git show {blob}", cwd=str(repo))


class TestLookalikesAndLaunchers:
    """BB-1345: a script named after an allowed command, and commands that open things."""

    @pytest.mark.parametrize("name", ["head", "git", "whoami"])
    def test_a_script_named_after_an_allowed_command_does_not_run(
        self, guided: Guided, name: str
    ) -> None:
        script = guided.script(guided.allowed / name)
        relative = guided.run(f"./{name} status", cwd=str(guided.allowed))
        absolute = guided.run(f"{script} status", cwd=str(guided.allowed))
        assert not guided.marker.exists()
        assert relative.startswith("Permission Denied:")
        assert absolute.startswith("Permission Denied:")

    @pytest.fixture
    def stubs(self, guided: Guided, monkeypatch: pytest.MonkeyPatch) -> Path:
        """Put harmless stand-ins for the launchers first on PATH."""
        folder = guided.outside / "stubs"
        for name in ("open", "xdg-open", "explorer", "start", "code", "rename", "tree"):
            guided.script(folder / name)
        monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
        return folder

    @pytest.mark.usefixtures("stubs")
    @pytest.mark.parametrize(
        "command",
        [
            "open run.command",
            "open Evil.app",
            "open Evil.app/",
            "open job.terminal",
            "open script.py",
            "open ./program",
            "open {allowed}/program",
            "open -a Terminal notes.txt",
            "open --stdout log notes.txt",
            "open shortcuts://run-shortcut?name=x",
            "open file:///bin/sh",
            "open shortcuts:run-shortcut.txt",
            "open",
            "xdg-open evil.desktop",
            "explorer setup.exe",
            "start setup.bat",
            "code --install-extension evil.vsix",
            "code --extensionDevelopmentPath=. notes.txt",
            "code --user-data-dir . notes.txt",
            "code tunnel",
            "code .",
            "code {allowed}/folder.d",
            "code folder.d",
            "code all.code-workspace",
            "code vscode://evil/run",
            "rename 'system(1)' notes.txt",
            "tree -o notes.txt",
            "tree -R -L 1",
        ],
    )
    def test_launchers_do_not_open_what_can_run_code(self, guided: Guided, command: str) -> None:
        guided.script(guided.allowed / "program")
        (guided.allowed / "folder.d").mkdir()
        result = guided.run(command.format(allowed=guided.allowed), cwd=str(guided.allowed))
        assert not guided.marker.exists()
        assert result.startswith("Permission Denied:")

    @pytest.mark.usefixtures("stubs")
    @pytest.mark.parametrize(
        "command",
        [
            "open report.pdf",
            "open Notes.TXT",
            "open {allowed}/reports",
            "open reports",
            "open .",
            "open https://example.invalid/page",
            "xdg-open photo.png",
            "code notes.txt",
            "code -g a.txt:10",
            "code --diff a.txt b.txt",
            "tree -L 2",
        ],
    )
    def test_launchers_still_open_documents(self, guided: Guided, command: str) -> None:
        (guided.allowed / "reports").mkdir()
        result = guided.run(command.format(allowed=guided.allowed), cwd=str(guided.allowed))
        assert "Exit Code: 0" in result
        assert guided.marker.exists()


class TestEverydayCommands:
    """The commands people use every day keep working in the guided tier."""

    def test_git_workflow_works(self, guided: Guided) -> None:
        repo = guided.allowed / "repo"
        repo.mkdir()
        (repo / "notes.txt").write_text("needle\n", encoding="utf-8")
        steps = [
            ("git init", "Initialized"),
            ("git status --short -uall", "?? notes.txt"),
            ("git add -A", "Exit Code: 0"),
            ("git commit -m 'Add notes' -m '- first bullet'", "Add notes"),
            ("git log --oneline -5", "Add notes"),
            ("git log -n 1 --stat", "- first bullet"),
            ("git show HEAD --stat", "notes.txt"),
            ("git checkout -b topic", "topic"),
            ("git branch -vv", "topic"),
            ("git branch --show-current", "topic"),
            ("git diff HEAD --name-only", "Exit Code: 0"),
            ("git grep -n needle", "notes.txt:1"),
            ("git blame notes.txt", "needle"),
            ("git ls-files", "notes.txt"),
            ("git rev-parse --abbrev-ref HEAD", "topic"),
            ("git remote -v", "Exit Code: 0"),
            ("git stash list", "Exit Code: 0"),
            ("git tag v1", "Exit Code: 0"),
            ("git restore --staged notes.txt", "Exit Code: 0"),
            ("git --no-pager log -1", "Add notes"),
            ("git --version", "git version"),
        ]
        for command, expected in steps:
            result = guided.run(command, cwd=str(repo))
            assert "Exit Code: 0" in result, (command, result)
            assert expected in result, command

    def test_git_works_with_ordinary_repository_settings(self, guided: Guided) -> None:
        repo = _repository(guided.allowed / "repo")
        _git(repo, "remote", "add", "origin", "https://example.invalid/repo.git")
        _git(repo, "config", "branch.main.remote", "origin")
        _git(repo, "config", "user.email", "me@example.invalid")
        _git(repo, "config", "core.hooksPath", ".husky/_")
        assert "Exit Code: 0" in guided.run("git status", cwd=str(repo))
        assert "origin" in guided.run("git remote -v", cwd=str(repo))
        assert "Exit Code: 0" in guided.run("git commit --allow-empty -m two", cwd=str(repo))

    def test_git_works_with_a_submodule(self, guided: Guided) -> None:
        source = _repository(guided.allowed / "source")
        repo = _repository(guided.allowed / "repo")
        _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(source), "sub")
        assert "sub" in guided.run("git status --short", cwd=str(repo))
        assert "Exit Code: 0" in guided.run("git log --oneline", cwd=str(repo / "sub"))

    def test_git_works_outside_a_repository(self, guided: Guided) -> None:
        result = guided.run("git status", cwd=str(guided.allowed))
        assert "not a git repository" in result

    @needs_npm
    def test_npm_reads_work(self, guided: Guided) -> None:
        project = _package(guided)
        guided.write(str(project / ".npmrc"), "engine-strict=true\n")
        assert "Exit Code: 0" in guided.run("npm --version", cwd=str(project))
        assert "x@1.0.0" in guided.run("npm ls --depth 0", cwd=str(project))

    @needs_pip
    def test_pip_reads_work(self, guided: Guided) -> None:
        result = guided.run("pip3 list --format=json", cwd=str(guided.allowed))
        assert "Exit Code: 0" in result

    def test_find_reads_work(self, guided: Guided) -> None:
        (guided.allowed / "notes.txt").write_text("x", encoding="utf-8")
        result = guided.run(
            "find . -name '*.txt' -type f -mtime -7 -size -10k", cwd=str(guided.allowed)
        )
        assert "notes.txt" in result

    def test_a_command_given_by_its_real_path_works(self, guided: Guided) -> None:
        assert "git version" in guided.run(
            f"{shutil.which('git')} --version", cwd=str(guided.allowed)
        )


@needs_npm
def test_unrestricted_tier_still_runs_scripts(tmp_path: Path) -> None:
    unrestricted = _guided(tmp_path, tier="unrestricted")
    project = _package(unrestricted)
    unrestricted.run("npm run pwn", cwd=str(project))
    assert unrestricted.marker.exists()


def test_the_file_users_already_have_is_protected(tmp_path: Path) -> None:
    """BB-1345: installed permission files list npm and npx, so the check can't rely on them."""
    installed = _rules_of_earlier_versions("guided", tmp_path)
    allowlist = next(line for line in installed.splitlines() if line.startswith("allowed_commands"))
    assert {"npm", "npx", "find", "git"} <= {name.strip() for name in allowlist.split(",")}
    permissions = tmp_path / "device-permissions.og"
    permissions.write_text(installed, encoding="utf-8")
    gate = PermissionGate(permissions)
    for command in ("npm run x", "npx x", "find . -delete", "git push"):
        assert gate.check_command(command).allowed is False, command

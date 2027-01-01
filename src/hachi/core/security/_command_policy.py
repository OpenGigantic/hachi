"""Decide which forms of an allowlisted command are safe without a person's approval.

The terminal allowlist names executables, but `npm`, `git`, `pip`, `find`, and the
launchers can run any program the agent can write to a file. This module lists the
sub-commands and options that only read, or that write in a way the filesystem rules
cover. Everything else is refused, so a new option is refused until it is added here.

These checks see only the command. `hachi.tools._terminal_workspace_guard` checks what
depends on the working directory, such as a repository's own config.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import TYPE_CHECKING

from hachi.core.security._names_on_disk import drop_ignored

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


@dataclass(frozen=True, slots=True)
class _Form:
    """The arguments a command may take.

    Attributes:
        options: Long options, spelled in full. One that ends in ``=`` needs a value.
        flags: Short options without a value, which can be bundled.
        joined: Short options whose value, if any, is joined to them.
        valued: Short options that need a value, joined or as the next argument.
        needs: Options of which one must be present.
        verbs: Allowed first operands, or empty if any operand is allowed.
        verb_first: Whether the first argument must be one of ``verbs``.
        operand: Pattern that every operand must match.
        operand_first: Whether the first argument must be an operand.
        max_operands: Largest number of operands.
    """

    options: frozenset[str] = frozenset()
    flags: str = ""
    joined: str = ""
    valued: str = ""
    needs: frozenset[str] = frozenset()
    verbs: frozenset[str] = frozenset()
    verb_first: bool = False
    operand: re.Pattern[str] | None = None
    operand_first: bool = False
    max_operands: int | None = None


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


_VERSION_ARGUMENTS = (["--version"], ["-v"], ["-V"])

_DIFF_OPTIONS = _words(
    "--stat --shortstat --numstat --name-only --name-status --summary --patch --no-patch "
    "--patch-with-stat --unified --raw --minimal --patience --histogram --diff-algorithm "
    "--word-diff --color --no-color --no-renames --find-renames --diff-filter --dirstat "
    "--ignore-all-space --ignore-space-change --ignore-space-at-eol --ignore-blank-lines "
    "--function-context --compact-summary --abbrev --full-index --relative --text --check "
    "--no-prefix --exit-code --quiet --no-ext-diff --no-textconv --cc --ignore-submodules"
)
_RANGE_OPTIONS = _words(
    "--all --branches --tags --remotes --since --until --after --before --author= --committer= "
    "--grep= --max-count --skip --reverse --first-parent --merges --no-merges --date --format "
    "--pretty --oneline --abbrev-commit --no-abbrev-commit --date-order --topo-order "
    "--author-date-order --left-right --cherry-pick --boundary --regexp-ignore-case "
    "--invert-grep --all-match --extended-regexp --fixed-strings"
)
_LOG_OPTIONS = (
    _DIFF_OPTIONS
    | _RANGE_OPTIONS
    | _words("--graph --decorate --no-decorate --follow --source --notes --no-notes")
)
_REF_OPTIONS = _words(
    "--contains --no-contains --merged --no-merged --points-at --sort --format --ignore-case"
)
_DIGITS = "0123456789"
_LOG = _Form(_LOG_OPTIONS, flags="psuwbRazWgitEF", joined=f"UMBLn{_DIGITS}", valued="SG")

_GIT_FORMS: Mapping[str, _Form] = {
    "add": _Form(
        _words("--all --update --verbose --dry-run --intent-to-add --ignore-errors --force"),
        flags="AuvnNf",
    ),
    "blame": _Form(
        _words("--show-email --show-name --show-number --porcelain --line-porcelain --date --root"),
        flags="wselftpn",
        joined="LM",
    ),
    "branch": _Form(
        _REF_OPTIONS
        | _words(
            "--list --all --remotes --verbose --show-current --column --no-column --color "
            "--no-color --abbrev --no-abbrev --move --track --no-track --quiet"
        ),
        flags="alrvqim",
        joined="t",
    ),
    "cat-file": _Form(flags="tspe"),
    "check-ignore": _Form(_words("--verbose --quiet --non-matching"), flags="vqn"),
    "checkout": _Form(valued="b", flags="q", needs=_words("-b"), max_operands=0),
    "commit": _Form(
        _words(
            "--message= --all --signoff --quiet --verbose --allow-empty --dry-run --amend "
            "--no-edit --author= --date= --short --porcelain --long --only --include"
        ),
        flags="asqv",
        valued="m",
        joined="u",
    ),
    "describe": _Form(
        _words("--tags --all --always --dirty --long --exact-match --abbrev --match --exclude")
    ),
    "diff": _Form(
        _DIFF_OPTIONS | _words("--staged --cached --merge-base"),
        flags="psuwbRazW",
        joined="UMB",
        valued="SG",
    ),
    "for-each-ref": _Form(_REF_OPTIONS | _words("--count")),
    "grep": _Form(
        _words(
            "--line-number --ignore-case --files-with-matches --files-without-match --name-only "
            "--count --word-regexp --cached --untracked --heading --break --after-context "
            "--before-context --context --extended-regexp --fixed-strings --perl-regexp "
            "--invert-match --show-function --max-depth --max-count --and --or --not --quiet "
            "--column --full-name --text --color --no-color --only-matching --all-match"
        ),
        flags="nilLwEFPGvhHqopWaI",
        joined=f"ABm{_DIGITS}",
        valued="e",
    ),
    "init": _Form(_words("--quiet --initial-branch"), flags="q", joined="b"),
    "log": _LOG,
    "ls-files": _Form(
        _words(
            "--cached --modified --others --deleted --stage --ignored --unmerged --full-name "
            "--exclude-standard --error-unmatch --directory --deduplicate --eol --abbrev"
        ),
        flags="modsuizt",
    ),
    "ls-tree": _Form(
        _words("--name-only --name-status --long --full-name --full-tree --abbrev"),
        flags="rtdlz",
    ),
    "merge-base": _Form(_words("--all --is-ancestor --octopus --independent"), flags="a"),
    "reflog": _Form(_LOG_OPTIONS, joined=f"n{_DIGITS}", verbs=_words("show")),
    "remote": _Form(_words("--verbose"), flags="v", verbs=_words("get-url")),
    "restore": _Form(_words("--staged --quiet"), flags="Sq", needs=_words("--staged -S")),
    "rev-list": _Form(
        _RANGE_OPTIONS | _words("--count --objects --left-only --right-only"),
        joined=f"n{_DIGITS}",
    ),
    "rev-parse": _Form(
        _words(
            "--show-toplevel --abbrev-ref --short --verify --quiet --git-dir --absolute-git-dir "
            "--git-common-dir --is-inside-work-tree --is-bare-repository --show-prefix --show-cdup "
            "--symbolic --symbolic-full-name --all --branches --tags --remotes"
        ),
        flags="q",
    ),
    "shortlog": _Form(
        _RANGE_OPTIONS | _words("--summary --numbered --email --group"),
        flags="sne",
        joined=f"w{_DIGITS}",
    ),
    "show": _LOG,
    "show-ref": _Form(
        _words("--head --heads --branches --tags --hash --dereference --verify --quiet --abbrev"),
        flags="dq",
        joined="s",
    ),
    "stash": _Form(
        _LOG_OPTIONS,
        flags="pu",
        joined=f"n{_DIGITS}",
        verbs=_words("list show"),
        verb_first=True,
    ),
    "status": _Form(
        _words(
            "--short --branch --porcelain --long --verbose --untracked-files --ignored "
            "--show-stash --ahead-behind --no-ahead-behind --renames --no-renames --find-renames "
            "--column --no-column"
        ),
        flags="sbvz",
        joined="uM",
    ),
    "switch": _Form(
        _words("--create= --quiet"), flags="q", needs=_words("--create"), max_operands=0
    ),
    "tag": _Form(
        _REF_OPTIONS | _words("--list --annotate --message= --column --color --no-color"),
        flags="lai",
        joined="n",
        valued="m",
    ),
    "version": _Form(_words("--build-options")),
}

# A name from the registry. A path, a URL, or `user/repo` makes npm run Git instead.
_NPM_PACKAGE = re.compile(r"(@[\w.-]+/)?[\w-][\w.-]*(@[\w.^~*+-]+)?")
_NPM_LIST = _Form(
    _words("--all --json --long --parseable --global --depth --omit --include --link"),
    flags="alpg",
    operand=_NPM_PACKAGE,
)
_NPM_VIEW = _Form(_words("--json"), operand=_NPM_PACKAGE, operand_first=True)
_NPM_FORMS: Mapping[str, _Form] = {
    **dict.fromkeys(("ls", "list", "ll", "la", "explain", "why", "outdated"), _NPM_LIST),
    **dict.fromkeys(("view", "info", "show", "v"), _NPM_VIEW),
}

_PIP_FORMS: Mapping[str, _Form] = {
    "check": _Form(),
    "freeze": _Form(
        _words("--all --local --user --exclude-editable --exclude --disable-pip-version-check"),
        flags="l",
    ),
    "help": _Form(),
    "list": _Form(
        _words(
            "--outdated --uptodate --editable --local --user --pre --format --not-required "
            "--exclude-editable --include-editable --exclude --verbose --quiet "
            "--disable-pip-version-check"
        ),
        flags="oeluvq",
    ),
    "show": _Form(_words("--files --verbose --disable-pip-version-check"), flags="fv"),
}

_SUBCOMMAND_FORMS: Mapping[str, Mapping[str, _Form]] = {
    "git": _GIT_FORMS,
    "npm": _NPM_FORMS,
    "npx": {},
    "pip": _PIP_FORMS,
    "pip3": _PIP_FORMS,
}

# -L and -follow are left out because they leave the folder through a symbolic link.
_FIND_PRIMARIES = _words(
    "-name -iname -path -ipath -wholename -iwholename -regex -iregex -regextype -type -xtype "
    "-maxdepth -mindepth -depth -size -mtime -atime -ctime -mmin -amin -cmin -newer -anewer "
    "-cnewer -newermt -newerct -newerat -user -group -uid -gid -nouser -nogroup -perm -empty "
    "-links -inum -samefile -print -print0 -printf -ls -prune -quit -not -and -or -a -o -true "
    "-false -mount -xdev -daystart -readable -writable -executable -E -s -x -d"
)
# A value such as `-7` in `-mtime -7`, or `-644` in `-perm -644`.
_FIND_NUMBER = re.compile(r"-\d+[A-Za-z]?")

_TREE = _Form(
    _words(
        "--noreport --dirsfirst --filesfirst --prune --du --si --filelimit --charset --gitignore "
        "--matchdirs --ignore-case --inodes --device --sort --timefmt --version"
    ),
    flags="adfipshugDFNQqrtUcvJXCnxS",
    joined="LPI",
)
_CODE = _Form(
    _words("--goto --diff --reuse-window --new-window --list-extensions --show-versions --version"),
    flags="gdrnv",
)

_OPENERS = _words("open xdg-open explorer start")
# Types that a viewer or an editor displays. A script, an app, or an installer runs instead.
_DOCUMENT_SUFFIXES = _words(
    ".txt .md .markdown .rst .log .pdf .rtf .csv .tsv .json .yaml .yml .toml .xml .html .htm "
    ".docx .xlsx .pptx .odt .ods .odp .pages .numbers .key .epub "
    ".png .jpg .jpeg .gif .webp .svg .bmp .tif .tiff .heic .mp3 .m4a .wav .flac .mp4 .mov .mkv"
)
_WEB_SCHEMES = ("http://", "https://")
# Two characters or more, because `C:` is a Windows drive.
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]+:")
_CODE_WORKSPACE = ".code-workspace"
# `code -g file:10:2` opens a file at a line and a column.
_LINE_NUMBER = re.compile(r"(:\d+){1,2}$")

_GIT_DIRECTORY_NAMES = _words(".git git~1")
_HOME_AT_START = re.compile(r"^(?:~|\$HOME|\$\{HOME\})(?=[/\\]|$)")


def _short_option_needs_next(token: str, form: _Form) -> bool | None:
    """Return whether the next argument is this bundle's value, or None if it isn't allowed."""
    body = token[1:]
    for index, letter in enumerate(body):
        if letter in form.flags:
            continue
        if letter in form.joined:
            return False
        if letter in form.valued:
            return index == len(body) - 1
        return None
    return False


def _option_needs_next(token: str, form: _Form) -> bool | None:
    """Return whether the next argument is this option's value, or None if it isn't allowed."""
    if not token.startswith("--"):
        return _short_option_needs_next(token, form)
    name, equals, _ = token.partition("=")
    if f"{name}=" in form.options:
        return not equals
    return False if name in form.options else None


def _split_arguments(args: Sequence[str], form: _Form) -> tuple[list[str], str | None]:
    """Return the operands, and the first option that ``form`` doesn't allow.

    Options are checked after ``--`` too, because the program may read that ``--`` as the
    value of the option before it.
    """
    operands: list[str] = []
    is_value = False
    for arg in args:
        if is_value:
            is_value = False
        elif arg == "--":
            continue
        elif arg.startswith("-") and arg != "-":
            needs_next = _option_needs_next(arg, form)
            if needs_next is None:
                return operands, arg
            is_value = needs_next
        else:
            operands.append(arg)
    return operands, None


def _operands_allowed(args: Sequence[str], operands: Sequence[str], form: _Form) -> bool:
    if form.max_operands is not None and len(operands) > form.max_operands:
        return False
    if form.operand_first and (not args or args[0].startswith("-")):
        return False
    if form.verb_first and (not args or args[0] not in form.verbs):
        return False
    if form.verbs and operands and operands[0] not in form.verbs:
        return False
    return form.operand is None or all(form.operand.fullmatch(item) for item in operands)


def _form_refusal(label: str, args: Sequence[str], form: _Form) -> str | None:
    operands, unknown = _split_arguments(args, form)
    if unknown is not None:
        return _refusal(f"{label} {unknown.partition('=')[0]}")
    before_paths = args[: args.index("--")] if "--" in args else args
    present = {token.partition("=")[0] for token in before_paths}
    if form.needs and not form.needs & present:
        return _refusal(f"{label} without {min(form.needs, key=len)}")
    if not _operands_allowed(args, operands, form):
        return _refusal(" ".join([label, *operands[:1]]))
    return None


def _refusal(form: str) -> str:
    return (
        f"'{form}' is blocked in this permission tier. Only forms known to be safe are allowed, "
        f"because {form.split()[0]} can run arbitrary code or bypass your filesystem rules."
    )


def _find_refusal(args: Sequence[str]) -> str | None:
    for token in args:
        known = token in _FIND_PRIMARIES or _FIND_NUMBER.fullmatch(token) is not None
        if token.startswith("-") and not known:
            return _refusal(f"find {token}")
    return None


def _target_refusal(stem: str, target: str, folder: Path | None) -> str | None:
    if "://" in target or (stem != "code" and _URL.match(target)):
        is_web_page = stem != "code" and target.lower().startswith(_WEB_SCHEMES)
        return None if is_web_page else _refusal(f"{stem} {target.partition(':')[0]}:")
    path = Path(_LINE_NUMBER.sub("", target) if stem == "code" else target)
    if folder is not None:
        path = (folder / path).resolve()
    is_folder = path.is_dir() if path.is_absolute() else _names_folder(target)
    if stem == "code":
        # Opening a folder or a workspace can run the tasks and settings stored in it.
        is_word = "." not in target and path.name == target
        allowed = not (is_folder or is_word or _CODE_WORKSPACE in path.name.lower())
    else:
        is_document = path.suffix.lower() in _DOCUMENT_SUFFIXES
        allowed = is_document or (not path.suffix and is_folder is not False)
    return None if allowed else _refusal(f"{stem} {target}")


def _names_folder(target: str) -> bool | None:
    """Return whether a relative target must be a folder, or None if its name doesn't say."""
    return True if target.endswith(("/", "\\")) or Path(target).name in {"", ".."} else None


def _is_launcher(stem: str) -> bool:
    return stem == "code" or stem in _OPENERS


def _launcher_refusal(stem: str, args: Sequence[str], folder: Path | None = None) -> str | None:
    if stem == "code":
        refusal = _form_refusal(stem, args, _CODE)
        if refusal is not None:
            return refusal
    elif not args or any(token.startswith("-") or not token for token in args):
        return _refusal(" ".join([stem, *args[:1]]))
    targets = (token for token in args if not token.startswith("-"))
    refusals = (_target_refusal(stem, target, folder) for target in targets)
    return next((refusal for refusal in refusals if refusal is not None), None)


def _subcommand_refusal(stem: str, args: Sequence[str]) -> str | None:
    if list(args) in _VERSION_ARGUMENTS:
        return None
    # The sub-command must come first. An option before it could take the next word as
    # its value, and the program would then run a later word instead.
    rest = args[1:] if stem == "git" and args[:1] == ["--no-pager"] else args
    if not rest:
        return _refusal(stem)
    # Case matters: on some systems `git STATUS` runs an alias instead of `git status`.
    form = _SUBCOMMAND_FORMS[stem].get(rest[0])
    label = f"{stem} {rest[0]}"
    return _refusal(label) if form is None else _form_refusal(label, rest[1:], form)


def command_words(command: str) -> list[str]:
    """Split a command into the words that its program gets.

    Every check and the code that runs the command use this function. A check that split the
    command in its own way could miss a path that the program then opens (BB-488).

    A command that can't be split gives an empty list, because the executor won't run it.
    """
    is_windows = os.name == "nt"
    try:
        words = shlex.split(command.strip(), posix=not is_windows)
    except ValueError:
        return []
    if is_windows:
        words = [word.strip("\"'") for word in words]
    return [*words[:1], *(_expand_home(word) for word in words[1:])]


def _expand_home(word: str) -> str:
    """Return *word* with ``~`` or ``$HOME`` at its start replaced, which a shell would do."""
    home = str(Path.home())
    return _HOME_AT_START.sub(lambda _match: home, word)


def path_candidates(word: str) -> list[str]:
    """Return every path that a program could read out of *word*.

    A folder can have a name like ``-x``, so an option that holds a separator can be a path
    itself. It can also carry one, as in ``--file=a/b`` and ``-fa/b``.
    """
    if not word.startswith("-"):
        return [word] if word else []
    values = [word.split("=", 1)[1]] if "=" in word else []
    if "/" in word or "\\" in word:
        values += [word] if word.startswith("--") else [word, word[2:]]
    if os.name == "nt":  # Quotes inside a word stay there.
        values = [value.strip("\"'") for value in values]
    return [_expand_home(value) for value in values if value]


def split_command(command: str) -> tuple[str, list[str]]:
    """Return the name the allowlist matches, such as ``npm`` for ``NPM.cmd``, and the arguments."""
    tokens = command_words(command)
    return (Path(tokens[0]).stem.lower(), tokens[1:]) if tokens else ("", [])


def _is_lookalike(program: str) -> bool:
    """Return whether a program given by its path isn't the one that its name would run."""
    name = PurePath(program).name
    if name == program:
        return False
    installed = shutil.which(name)
    return installed is None or os.path.normcase(installed) != os.path.normcase(program)


def refuse_command(command: str) -> str | None:
    """Return why an allowlisted command is blocked below the unrestricted tier.

    Args:
        command: The command as the agent wrote it.

    Returns:
        A reason to show the user, or None if the command is safe to run.
    """
    stem, args = split_command(command)
    program = next(iter(command_words(command)), "")
    refusal: str | None = None
    if _is_lookalike(program):
        refusal = (
            f"'{program}' is blocked in this permission tier because it isn't the installed "
            f"'{stem}', and a file with that name can run arbitrary code."
        )
    elif stem in _SUBCOMMAND_FORMS:
        refusal = _subcommand_refusal(stem, args)
    elif stem == "find":
        refusal = _find_refusal(args)
    elif stem == "tree":
        refusal = _form_refusal(stem, args, _TREE)
    elif _is_launcher(stem):
        refusal = _launcher_refusal(stem, args)
    elif stem in {"ren", "rename"}:
        # The Perl `rename` runs its first argument as code.
        refusal = _refusal(stem)
    return refusal


def refuse_launch(command: str, folder: Path) -> str | None:
    """Return why a launcher may not open its targets, now that its folder is known.

    Args:
        command: The command as the agent wrote it.
        folder: The working directory that relative targets belong to.

    Returns:
        A reason to show the user, or None if the targets are safe to open or the command
        isn't a launcher.
    """
    stem, args = split_command(command)
    return _launcher_refusal(stem, args, folder) if _is_launcher(stem) else None


def refuse_repository_write(path: Path, operation: str) -> str | None:
    """Return why ``path`` may not be changed, if it is part of a Git repository's own data.

    Args:
        path: Resolved path of the file to change.
        operation: The filesystem operation, such as ``write`` or ``read``.

    Returns:
        A reason to show the user, or None.
    """
    if operation not in {"write", "delete"}:
        return None
    # Windows ignores trailing dots and spaces, and `:` starts a stream name there.
    names = {drop_ignored(part).partition(":")[0].rstrip(" .").lower() for part in path.parts}
    if names.isdisjoint(_GIT_DIRECTORY_NAMES):
        return None
    return (
        f"'{path}' is part of a Git repository's own data. Hooks and settings there can run "
        "arbitrary code the next time Git runs."
    )

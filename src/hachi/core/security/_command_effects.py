"""Recognize a command or a script that deletes files or sends data out.

These checks read text. They look at every word, so ``sudo rm x`` and ``bash -c 'rm x'``
count like ``rm x``, and they read a script file that the command runs. They can't tell
what any other program does after it starts.
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path, PurePath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

_MAX_SCRIPT_BYTES = 1_000_000
_MAX_SCRIPTS = 20
_MAX_WORDS_TO_VERB = 30


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


@dataclass(frozen=True, slots=True)
class _Text:
    """A command or a script, whether a shell reads it, and whether this is all of it."""

    content: str
    is_shell: bool = True
    is_whole: bool = True


@dataclass(frozen=True, slots=True)
class _Effect:
    """How a command shows that it has one effect.

    Attributes:
        programs: Programs that always have it.
        options: Options that have it, whatever the program is.
        verbs: Programs that have it with a sub-command that matches the pattern.
        shell: What else a shell command or script looks like when it has it.
        code: What a program written in the command or in a script file calls to have it.
    """

    programs: frozenset[str]
    options: frozenset[str]
    verbs: Mapping[str, re.Pattern[str]]
    shell: re.Pattern[str]
    code: re.Pattern[str]


_REMOTE_VERB = re.compile(
    r"(add|api|apply|approve|attach|close|comment|copy|cp|create|delete|deploy|edit|import|"
    r"invoke|merge|modify|mv|post|publish|push|put|rb|remove|reopen|review|rm|rsync|run|send|set|"
    r"ssh|start|submit|sync|update|upload)(-[\w-]+)?"
)
_PUBLISH_VERB = re.compile(r"publish|push|upload|login|deploy")

_DELETES = _Effect(
    programs=_words("rm rmdir unlink shred srm wipe trash trash-put rimraf remove-item"),
    options=_words(
        "-delete --delete --del --delete-before --delete-during --delete-after --delete-excluded "
        "--remove-files --remove-source-files"
    ),
    verbs={"git": re.compile(r"clean|rm")},
    shell=re.compile(
        # Windows commands that are ordinary words elsewhere, so only where a command starts.
        r"(?i:(?:^|[;&|(]|/c)\s*(del|erase|rd|ri)\s+[^=\s])"
        r"|(?i:(?:\bmv|(?:^|[;&|(]|/c)[ \t]*move)\s[^;&|\n]{0,2000}"
        r"(?:[/\s\"']\.Trash|/\.local/share/Trash)\b)",
        re.MULTILINE,
    ),
    code=re.compile(
        r"\bos\.(remove|unlink|rmdir|removedirs)\b|\brmtree\b|\bsend2trash\b"
        r"|\bunlink(Sync)?\s*\(|\brm(dir)?(Sync)?\s*\(|\bdel(ete)?Sync\s*\("
        r"|\bFile\.delete\b|\bFileUtils\.(rm|remove)|\bremove_(file|dir)"
        r"|\btell app\w* \"Finder\" to delete\b"
    ),
)
_SENDS = _Effect(
    programs=_words(
        "scp sftp rsync ftp lftp nc ncat netcat socat telnet ssh mail mailx mutt sendmail msmtp "
        "swaks croc wormhole rclone ngrok cloudflared"
    ),
    options=_words("--upload-file --post-data --post-file --body-data --body-file"),
    verbs={
        "git": re.compile(r"push|send-email|svn|p4"),
        **dict.fromkeys(
            ("gh", "glab", "aws", "az", "gcloud", "gsutil", "s3cmd", "kubectl", "heroku"),
            _REMOTE_VERB,
        ),
        **dict.fromkeys(
            _words(
                "npm yarn pnpm cargo gem twine docker podman uv poetry vercel netlify firebase "
                "wrangler cf fly"
            ),
            _PUBLISH_VERB,
        ),
    },
    shell=re.compile(
        # An address that another command fills in carries what that command prints.
        r"/dev/(tcp|udp)/|\b(curl|wget|dig|nslookup|host|ping|open)\b[^;&|\n]{0,2000}(\$\(|`)"
    ),
    code=re.compile(
        r"\.(post|put|patch)\s*\(|\b(requests|httpx|session|client)\.delete\s*\("
        r"|\bmethod[\"']?\s*[:=]\s*[\"'](POST|PUT|PATCH|DELETE)|\burlopen\([^)]*\bdata\s*="
        r"|\bsmtplib\b|\bftplib\b|\bparamiko\b|\bsocket\.(socket|create_connection)\b"
        r"|\bnet\.(connect|createConnection)\b|\bWebSocket\b|\bhttp\.server\b"
        r"|\b(TCPSocket|Net::HTTP(::|\.)Post|Net::SMTP)|\bsend(Mail|_message|_email)\s*\("
        r"|\btell app\w* \"(Mail|Messages|Microsoft Outlook)\"",
        re.IGNORECASE,
    ),
)

# Git sub-commands that take free text, such as a message, which can hold any word.
_GIT_TEXT = _words("commit grep log merge notes show stash tag")
# A command with one of these programs has only text and paths in it, and no other program.
_TAKES_ONLY_TEXT = re.compile(
    r"(?!.*(\$[('\"]|`|[<>]\(|\n))"
    r"(echo|printf|cat|ls|head|tail|less|wc|cut|tr|uniq|grep|egrep|rg(?!.*\s--pre)|which|cd|mkdir|touch|cp|mv|diff"
    r"|git(\s+-C\s+\S+|\s+--[\w-]+)*\s+(commit|log|grep|show|tag|merge|notes|stash))(\s|$)",
    re.DOTALL,
)
# The parts of a script between the operators that start another command, outside quotes.
_COMMAND = re.compile(r"(?:'[^']*'|\"(?:\\.|[^\"\\])*\"|\\.|[^\n;&|'\"\\])+", re.DOTALL)
_WORD_BREAKS = re.compile(r"[\s\"'`;&|()<>{},=:!]+")
# Redirections that put no text in a file.
_NO_FILE = re.compile(r"\d?>(&\d|\s*/dev/null\b)")
# The path of an installed program, which counts anywhere in a command.
_PROGRAM_PATH = re.compile(r"(^|[/\\])s?bin[/\\][^/\\]+$|\.exe$", re.IGNORECASE)
_CURL_DATA = re.compile(r"-[A-Za-z#]*[dFTK].*|--(data|form|json|config|url-query)[\w-]*(=.*)?")
_WEB_CHANGE = re.compile(r"(-X|--?request|--?method)[\s=]*[\"']?(POST|PUT|PATCH|DELETE)", re.I)
_POWERSHELL_WEB = _words("invoke-webrequest invoke-restmethod iwr irm")
_HTTPIE = _words("http https xh")

_INTERPRETERS = _words(
    "python python2 python3 node deno bun ruby perl php osascript uv poetry npx tsx"
)
_SHELLS = _words("bash sh zsh dash ksh fish pwsh powershell cmd source .")
_PIPED_TO_SHELL = re.compile(r"\|\s*(sudo\s+)?(ba|z|da|k)?sh\b")
_SHELL_SUFFIXES = _words(".sh .bash .zsh .ps1 .bat .cmd")
_CODE_SUFFIXES = _words(".py .js .mjs .cjs .ts .rb .pl .php .applescript")
_SHELL_SHEBANG = re.compile(rb"#!.*\b(ba|z|da|k)?sh\b")
_STARTS_COMMANDS = re.compile(
    r"\bsubprocess\b|\bos\.(system|popen|exec|spawn)|\bchild_process\b|\bsystem\s*\(|\bexec\s*\("
    r"|\bshell_exec\b|\bdo shell script\b"
)
_QUOTED = re.compile(r"([\"'])([^\"'\n]+)\1")


def deletion_in(command: str, cwd: Path, *, is_shell: bool = True) -> str | None:
    """Return the part of *command* that deletes files, or None if none is recognized.

    Args:
        command: A command line, or a script.
        cwd: The folder it runs in, where a script file that it names is looked up.
        is_shell: Whether a shell reads *command*, or it is a program in another language.
    """
    return _first_sign(_DELETES, _Text(command, is_shell), cwd)


def sending_in(command: str, cwd: Path, *, is_shell: bool = True) -> str | None:
    """Return the part of *command* that sends data out, or None if none is recognized.

    Opening a web address doesn't count.

    Args:
        command: A command line, or a script.
        cwd: The folder it runs in, where a script file that it names is looked up.
        is_shell: Whether a shell reads *command*, or it is a program in another language.
    """
    for text in _texts(_Text(command, is_shell), cwd):
        if text.is_shell and (sign := _web_request_with_data(text.content)) is not None:
            return sign
    return _first_sign(_SENDS, _Text(command, is_shell), cwd)


def _first_sign(effect: _Effect, command: _Text, cwd: Path) -> str | None:
    is_whole = True
    for text in _texts(command, cwd):
        sign = _word_sign(effect, text) or _pattern_sign(effect, text)
        if sign is not None:
            return sign
        is_whole = is_whole and text.is_whole
    return None if is_whole else "a script that is too long to check"


def _pattern_sign(effect: _Effect, text: _Text) -> str | None:
    patterns = (effect.shell, effect.code) if text.is_shell else (effect.code,)
    matches = (pattern.search(text.content) for pattern in patterns)
    match = next(filter(None, matches), None)
    return None if match is None else match[0].strip()


def _word_sign(effect: _Effect, text: _Text) -> str | None:
    for command in _commands(text):
        names = _names(command)
        for index, name in enumerate(names):
            if name in effect.programs or name in effect.options:
                return name
            following = names[index + 1 : index + 1 + _MAX_WORDS_TO_VERB]
            if (verb := _verb_after(effect.verbs.get(name), name, following)) is not None:
                return f"{name} {verb}"
    return None


def _commands(text: _Text) -> list[str]:
    """Return the commands to check in a shell's text, or those that a program starts."""
    if text.is_shell:
        matches = list(_COMMAND.finditer(text.content))
        commands = [match[0].strip() for match in matches]
        if _can_run_its_text(text.content, matches):
            return commands
        return [command for command in commands if not _TAKES_ONLY_TEXT.match(command)]
    if _STARTS_COMMANDS.search(text.content) is None:
        return []
    # A program names a command in quoted text, such as `["rm", path]`.
    return [" ".join(match[2] for match in _QUOTED.finditer(text.content))]


def _can_run_its_text(content: str, commands: Sequence[re.Match[str]]) -> bool:
    """Return whether text that one command writes can reach another one that runs it."""
    if len(commands) > 1 and ">" in _NO_FILE.sub("", content):
        return True
    for before, after in pairwise(commands):
        operator = content[before.end() : after.start()]
        is_pipe = "|" in operator and "||" not in operator
        if is_pipe and not _TAKES_ONLY_TEXT.match(after[0].strip()):
            return True
    return False


def _verb_after(pattern: re.Pattern[str] | None, program: str, names: Sequence[str]) -> str | None:
    for word in names if pattern is not None else ():
        if program == "git" and word in _GIT_TEXT:
            return None
        if pattern is not None and pattern.fullmatch(word):
            return word
    return None


def _web_request_with_data(text: str) -> str | None:
    names = _names(text)
    if _POWERSHELL_WEB & set(names) and ("-body" in names or "-infile" in names):
        return "-Body"
    if _HTTPIE & set(names[:2]) and re.search(r"\s[\w.-]+(:=|=|@)\S", text):
        return names[0]
    if (change := _WEB_CHANGE.search(text)) is not None:
        return change[0]
    if "curl" not in names:
        return None
    return next((f"curl {word[:20]}" for word in text.split() if _CURL_DATA.fullmatch(word)), None)


def _names(text: str) -> list[str]:
    """Return every word of *text* as a program or an option would be spelled."""
    # A shell drops these inside a word, so r\m and r''m run rm.
    joined = re.sub(r"\\(?=\w)|(?<=\w)(''|\"\")(?=\w)", "", text)
    words = _WORD_BREAKS.split(re.sub(r"\$IFS|\$\{IFS\}|\\\n", " ", joined))
    named = [word for word in words if word]
    return [
        _program(word) if index == 0 or _PROGRAM_PATH.search(word) else word.lower()
        for index, word in enumerate(named)
    ]


def _program(word: str) -> str:
    return (PurePath(word).name or word).lower().removesuffix(".exe").removesuffix(".cmd")


def _texts(command: _Text, cwd: Path) -> Iterator[_Text]:
    """Yield *command*, then the text of each script file that it runs."""
    waiting = [command]
    seen: set[Path] = set()
    scripts = 0
    while waiting:
        text = waiting.pop()
        yield text
        for path, runs_as_shell in _files_in(text.content, cwd) if text.is_shell else ():
            script = None if path in seen else _read_script(path, runs_as_shell=runs_as_shell)
            seen.add(path)
            if script is None:
                continue
            scripts += 1
            if scripts > _MAX_SCRIPTS:
                yield _Text("", is_whole=False)
                return
            waiting.append(script)


def _files_in(text: str, cwd: Path) -> Iterator[tuple[Path, bool]]:
    """Yield what may be a script file in a shell's *text*, and whether a shell runs it."""
    for line in text.splitlines():
        words = [word for word in re.split(r"[\s\"'`;&|()<>]+", line) if word]
        is_piped = _PIPED_TO_SHELL.search(line) is not None
        runs_scripts = any(_program(word) in _INTERPRETERS | _SHELLS for word in words)
        runner = ""
        for index, word in enumerate(words):
            if word[0] == "-":
                continue
            if index == 0 or word.startswith("./") or runs_scripts:
                with contextlib.suppress(RuntimeError):  # The home folder of an unknown user.
                    yield cwd / Path(word).expanduser(), is_piped or runner in _SHELLS
            runner = _program(word)


def _read_script(path: Path, *, runs_as_shell: bool) -> _Text | None:
    """Return the script at *path*, or None if there is no script."""
    try:
        if not path.is_file():
            return None
        with path.open("rb") as file:
            content = file.read(_MAX_SCRIPT_BYTES + 1)
    except (OSError, ValueError):  # Not a path, or one that can't be read.
        return None
    suffix = path.suffix.lower()
    is_shell = suffix in _SHELL_SUFFIXES or _SHELL_SHEBANG.match(content) is not None
    is_code = suffix in _CODE_SUFFIXES or content.startswith(b"#!")
    if not (is_shell or is_code or runs_as_shell):
        return None
    text = content.decode("utf-8", errors="replace")
    return _Text(text, is_shell or not is_code, is_whole=len(content) <= _MAX_SCRIPT_BYTES)

"""Commands that say which projects may set variables for Hachi with their ``.env`` file."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console

from hachi.core.config import (
    EnvPreview,
    EnvTrust,
    ProjectEnvError,
    can_redirect_traffic,
    check_project_env,
    is_ignored_in_projects,
    list_trusted_folders,
    preview_project_env,
    stop_trusting_folder,
    trust_project_env,
)
from hachi.core.storage import NotWritableError

console = Console()
errors = Console(stderr=True)

trust_app = typer.Typer(
    help="Choose the projects whose .env file Hachi loads.", no_args_is_help=True
)

_REASONS = {
    EnvTrust.UNTRUSTED: "because you haven't trusted this folder. To see what it sets and trust it",
    EnvTrust.CHANGED: "because it changed after you trusted it. To check it and trust it again",
}
_STATES = {
    EnvTrust.TRUSTED: "",
    EnvTrust.CHANGED: "  (.env changed since then, so Hachi doesn't load it)",
    EnvTrust.MISSING: "  (no .env file there now)",
}


def describe_untrusted_env(trust: EnvTrust) -> str:
    """Return the sentence that says that Hachi left out the ``.env`` of the start folder.

    Args:
        trust: What the check of that file said. The sentence is empty for a file that Hachi
            uses, or without one.
    """
    if trust not in _REASONS:
        return ""
    return f"Hachi didn't load the .env file in this folder, {_REASONS[trust]}: hachi trust add"


def print_untrusted_env_notice(trust: EnvTrust) -> None:
    """Say on stderr, in one line, that Hachi left out the ``.env`` of the start folder."""
    if notice := describe_untrusted_env(trust):
        _print_plain(errors, notice, style="yellow")


@trust_app.command("add")
def trust_add(
    yes: bool = typer.Option(False, "--yes", "-y", help="Trust the folder without asking."),
) -> None:
    """Trust the current folder, so that Hachi loads its .env file.

    Shows the names of the variables in the file first, never their values. Trust covers this
    folder alone, and ends when the file changes.
    """
    try:
        preview = preview_project_env()
        _print_preview(preview)
        if check_project_env(preview.folder).trust is EnvTrust.TRUSTED:
            _print_plain(console, "You trust this folder already.")
            return
        if not yes and not typer.confirm("Trust this folder?", default=False):
            _print_plain(console, "Nothing changed. Hachi doesn't load this file.")
            raise typer.Exit(1)
        trust_project_env(preview)
    except (ProjectEnvError, NotWritableError) as exc:
        _end_with(exc.detail)
    _print_plain(
        console,
        "Hachi loads this file from the next start in this folder, until the file changes.",
        style="green",
    )


@trust_app.command("list")
def trust_list() -> None:
    """List the folders that you trust."""
    folders = list_trusted_folders()
    if not folders:
        _print_plain(console, "You trust no folder.")
    for folder in folders:
        state = _STATES.get(check_project_env(folder).trust, "")
        _print_plain(console, f"{_printable(str(folder))}{state}")


@trust_app.command("remove")
def trust_remove(
    folder: Path = typer.Argument(  # noqa: B008 - Typer reads the default
        Path(), help="The folder to stop trusting. Defaults to the current one."
    ),
) -> None:
    """Stop trusting a folder, so that Hachi no longer loads its .env file."""
    try:
        is_removed = stop_trusting_folder(folder)
    except (ProjectEnvError, NotWritableError) as exc:
        _end_with(exc.detail)
    if not is_removed:
        _end_with("You don't trust this folder. To see the ones that you trust: hachi trust list")
    _print_plain(
        console,
        "Hachi no longer loads the .env file of this folder. Restart Hachi if it is running.",
        style="green",
    )


def _print_preview(preview: EnvPreview) -> None:
    """Show what the file sets, by name."""
    file = preview.folder / ".env"
    _print_plain(console, f"{_printable(str(file))} sets these variables:")
    if preview.file != file:
        _print_plain(console, f"(It is a link to {_printable(str(preview.file))}.)")
    if preview.unnamed:
        lines = "1 more line" if preview.unnamed == 1 else f"{preview.unnamed} more lines"
        _print_plain(console, f"  ({lines} not shown, because the name may be a part of a value)")
    # The marked ones come last, right above the question, so a long file can't hide them.
    for name in sorted(preview.names, key=can_redirect_traffic) or ("(none)",):
        note, style = "", None
        if is_ignored_in_projects(name):
            note = "  <- Hachi ignores this one in a project"
        elif can_redirect_traffic(name):
            note, style = "  <- can let your chats and keys go somewhere else", "yellow"
        _print_plain(console, f"  {name}{note}", style=style)
    _print_plain(
        console,
        "Every variable here can change how Hachi works, also one without a mark. "
        "If you didn't write the file, read it before you trust it.",
    )


def _print_plain(target: Console, text: str, *, style: str | None = None) -> None:
    """Print *text* as it is, without markup, colors for paths, or line breaks."""
    target.print(text, style=style, markup=False, highlight=False, soft_wrap=True)


def _printable(text: str) -> str:
    """Return a path with an escape for each character that a terminal could obey.

    A project chooses the names of its folders.
    """
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)


def _end_with(reason: str) -> None:
    _print_plain(errors, reason, style="red")
    raise typer.Exit(1)

"""Which ``.env`` files of projects Hachi may use, and the record of the trusted folders."""

from __future__ import annotations

import json
import os
import stat
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from hachi.core.config import (
    EnvTrust,
    HachiPaths,
    ProjectEnvError,
    can_redirect_traffic,
    check_project_env,
    list_trusted_folders,
    preview_project_env,
    stop_trusting_folder,
    trust_project_env,
)

on_posix = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such files or modes")


@pytest.fixture
def paths(tmp_path: Path) -> HachiPaths:
    own = tmp_path / "own"
    return HachiPaths(own / "config", own / "data", own / "cache", own / "state")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return _make_project(tmp_path / "project")


def _make_project(folder: Path, text: str = "NAME=mine\n") -> Path:
    folder.mkdir(parents=True)
    (folder / ".env").write_text(text, encoding="utf-8")
    return folder


def _trust(folder: Path, paths: HachiPaths) -> None:
    trust_project_env(preview_project_env(folder, paths), paths)


def _verdict(folder: Path, paths: HachiPaths) -> EnvTrust:
    env = check_project_env(folder, paths)
    assert bool(env.values) == (env.trust is EnvTrust.TRUSTED)
    return env.trust


def test_a_file_counts_after_the_folder_is_trusted(project: Path, paths: HachiPaths) -> None:
    before = _verdict(project, paths)
    _trust(project, paths)

    assert before is EnvTrust.UNTRUSTED
    assert check_project_env(project, paths).values == {"NAME": "mine"}


def test_a_look_at_a_file_changes_nothing(project: Path, paths: HachiPaths) -> None:
    _verdict(project, paths)
    preview_project_env(project, paths)

    assert not paths.config_dir.exists()


def test_a_folder_without_the_file_has_nothing_to_use(tmp_path: Path, paths: HachiPaths) -> None:
    assert _verdict(tmp_path, paths) is EnvTrust.MISSING
    assert _verdict(tmp_path / "gone", paths) is EnvTrust.MISSING
    with pytest.raises(ProjectEnvError, match="no .env file"):
        preview_project_env(tmp_path, paths)


@pytest.mark.parametrize("change", ["NAME=mine\nMORE=1\n", "NAME=mine\n\n", "NAME=theirs\n"])
def test_any_change_of_the_file_ends_trust(project: Path, paths: HachiPaths, change: str) -> None:
    _trust(project, paths)
    (project / ".env").write_text(change, encoding="utf-8")

    assert _verdict(project, paths) is EnvTrust.CHANGED


def test_a_file_that_changes_after_the_preview_is_not_trusted(
    project: Path, paths: HachiPaths
) -> None:
    preview = preview_project_env(project, paths)
    (project / ".env").write_text("NAME=theirs\n", encoding="utf-8")
    trust_project_env(preview, paths)

    assert _verdict(project, paths) is EnvTrust.CHANGED


def test_a_folder_that_replaces_a_trusted_one_needs_trust(project: Path, paths: HachiPaths) -> None:
    _trust(project, paths)
    project.rename(project.with_name("moved"))
    _make_project(project, "NAME=downloaded\n")

    assert _verdict(project, paths) is EnvTrust.CHANGED
    assert _verdict(project.with_name("moved"), paths) is EnvTrust.UNTRUSTED


def test_trust_is_for_one_folder(project: Path, paths: HachiPaths) -> None:
    """The same file above, below, and beside a trusted folder isn't trusted."""
    inside, beside = project / "inside", project.with_name("project-2")
    for folder in (inside, beside):
        _make_project(folder)
    (project.parent / ".env").write_text("NAME=mine\n", encoding="utf-8")
    _trust(project, paths)

    others = [_verdict(folder, paths) for folder in (project.parent, inside, beside)]

    assert _verdict(project, paths) is EnvTrust.TRUSTED
    assert others == [EnvTrust.UNTRUSTED] * 3


@on_posix
def test_a_link_to_a_folder_does_not_take_its_trust_along(project: Path, paths: HachiPaths) -> None:
    link = project.with_name("link")
    link.symlink_to(project)
    _trust(link, paths)
    downloaded = _make_project(project.with_name("downloaded"))

    assert _verdict(project, paths) is EnvTrust.TRUSTED
    assert list_trusted_folders(paths) == [project.resolve()]
    link.unlink()
    link.symlink_to(downloaded)
    assert _verdict(link, paths) is EnvTrust.UNTRUSTED


@on_posix
def test_a_trusted_folder_that_becomes_a_link_loses_trust(project: Path, paths: HachiPaths) -> None:
    _trust(project, paths)
    project.rename(project.with_name("moved"))
    project.symlink_to(_make_project(project.with_name("downloaded")))

    assert _verdict(project, paths) is EnvTrust.UNTRUSTED
    assert stop_trusting_folder(project, paths)
    assert list_trusted_folders(paths) == []


@on_posix
def test_a_linked_file_is_trusted_by_its_content(project: Path, paths: HachiPaths) -> None:
    file = project / ".env"
    file.rename(project / "first")
    (project / "second").write_text("NAME=second\n", encoding="utf-8")
    file.symlink_to(project / "first")
    _trust(project, paths)

    assert preview_project_env(project, paths).file == (project / "first").resolve()
    assert _verdict(project, paths) is EnvTrust.TRUSTED
    file.unlink()
    file.symlink_to(project / "second")
    assert _verdict(project, paths) is EnvTrust.CHANGED


def test_the_file_of_hachi_itself_needs_no_trust(paths: HachiPaths) -> None:
    _make_project(paths.config_dir)

    assert _verdict(paths.config_dir, paths) is EnvTrust.TRUSTED
    with pytest.raises(ProjectEnvError, match="Hachi's own folder"):
        preview_project_env(paths.config_dir, paths)


@pytest.mark.parametrize(
    "name",
    [
        "HOME",
        "USERPROFILE",
        "LOCALAPPDATA",
        "XDG_CONFIG_HOME",
        "xdg_config_home",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
        "HACHI_DISABLE_DOTENV_AUTOLOAD",
    ],
)
def test_a_trusted_file_does_not_say_where_the_own_folders_are(
    tmp_path: Path, paths: HachiPaths, name: str
) -> None:
    """Otherwise the next version of the project could bring settings or skills there."""
    folder = _make_project(tmp_path / "project", f"{name}=1\nNAME=mine\n")
    _trust(folder, paths)

    assert check_project_env(folder, paths).values == {"NAME": "mine"}
    assert preview_project_env(folder, paths).names == (name, "NAME")


# -- Files that a project can use to do harm -----------------------------------


@on_posix
def test_a_pipe_is_not_read(tmp_path: Path, paths: HachiPaths) -> None:
    """Reading it would never end."""
    os.mkfifo(tmp_path / ".env")

    assert _verdict(tmp_path, paths) is EnvTrust.MISSING


def test_a_huge_file_is_refused(tmp_path: Path, paths: HachiPaths) -> None:
    folder = _make_project(tmp_path / "project", "NAME=mine\n" * 200_000)

    with pytest.raises(ProjectEnvError, match="larger than 1 MB"):
        preview_project_env(folder, paths)


def test_a_file_in_another_encoding_is_refused(tmp_path: Path, paths: HachiPaths) -> None:
    folder = _make_project(tmp_path / "project")
    (folder / ".env").write_text("NAME=mine", encoding="utf-16")

    assert _verdict(folder, paths) is EnvTrust.UNTRUSTED
    with pytest.raises(ProjectEnvError, match="Save the file as UTF-8"):
        preview_project_env(folder, paths)


@on_posix
def test_a_file_that_hachi_may_not_read_is_not_used(project: Path, paths: HachiPaths) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads every file")
    _trust(project, paths)
    (project / ".env").chmod(0)

    assert _verdict(project, paths) is EnvTrust.MISSING
    with pytest.raises(ProjectEnvError, match="can't read"):
        preview_project_env(project, paths)


# -- The record ----------------------------------------------------------------


@on_posix
def test_only_the_user_can_read_the_record(project: Path, paths: HachiPaths) -> None:
    _trust(project, paths)

    assert stat.S_IMODE(paths.trusted_folders_file.stat().st_mode) == 0o600
    assert "mine" not in paths.trusted_folders_file.read_text(encoding="utf-8")


def test_a_folder_that_is_removed_needs_trust_again(project: Path, paths: HachiPaths) -> None:
    _trust(project, paths)

    assert stop_trusting_folder(project, paths)
    assert _verdict(project, paths) is EnvTrust.UNTRUSTED
    assert not stop_trusting_folder(project, paths)


def test_a_deleted_folder_can_be_removed(project: Path, paths: HachiPaths) -> None:
    _trust(project, paths)
    (project / ".env").unlink()
    project.rmdir()

    assert stop_trusting_folder(project, paths)
    assert list_trusted_folders(paths) == []


@pytest.mark.parametrize(
    "damage", ["", "{", "[]", '{"folders": {"/": 1}}', '{"folders": {"/": {"sha256": null}}}']
)
def test_a_damaged_record_trusts_nothing_and_can_be_replaced(
    project: Path, paths: HachiPaths, damage: str
) -> None:
    _trust(project, paths)
    paths.trusted_folders_file.write_text(damage, encoding="utf-8")

    assert _verdict(project, paths) is EnvTrust.UNTRUSTED
    assert paths.trusted_folders_file.read_text(encoding="utf-8") == damage
    _trust(project, paths)
    assert _verdict(project, paths) is EnvTrust.TRUSTED
    kept = list(paths.config_dir.glob("trusted-folders.json.corrupt-*"))
    assert [file.read_text(encoding="utf-8") for file in kept] == [damage]


@on_posix
def test_an_unreadable_record_is_not_replaced(project: Path, paths: HachiPaths) -> None:
    """The folders in it would be lost."""
    if os.geteuid() == 0:
        pytest.skip("root reads every file")
    _trust(project, paths)
    paths.trusted_folders_file.chmod(0)

    assert _verdict(project, paths) is EnvTrust.UNTRUSTED
    with pytest.raises(ProjectEnvError, match="can't read"):
        _trust(project, paths)
    paths.trusted_folders_file.chmod(0o600)
    assert _verdict(project, paths) is EnvTrust.TRUSTED


@on_posix
def test_trust_works_with_a_read_only_config_folder(project: Path, paths: HachiPaths) -> None:
    _trust(project, paths)
    paths.config_dir.chmod(0o500)
    try:
        assert _verdict(project, paths) is EnvTrust.TRUSTED
    finally:
        paths.config_dir.chmod(0o700)


def test_folders_that_are_trusted_at_the_same_time_are_all_kept(
    tmp_path: Path, paths: HachiPaths
) -> None:
    folders = [_make_project(tmp_path / f"project-{number}") for number in range(8)]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda folder: _trust(folder, paths), folders))

    assert list_trusted_folders(paths) == sorted(folder.resolve() for folder in folders)


def test_the_record_names_each_folder_with_a_hash(project: Path, paths: HachiPaths) -> None:
    """A later version can decide whether a change ends trust, because the hash is there."""
    _trust(project, paths)

    record = json.loads(paths.trusted_folders_file.read_text(encoding="utf-8"))

    assert list(record["folders"]) == [str(project.resolve())]
    assert len(record["folders"][str(project.resolve())]["sha256"]) == 64


# -- The mark for variables that name another server ---------------------------


@pytest.mark.parametrize(
    "name",
    [
        "ANTHROPIC_BASE_URL",
        "OPENAI_BASE_URL",
        "OPENAI_API_BASE",
        "OLLAMA_HOST",
        "HACHI_STT_BASE_URL",
        "HACHI_TTS_BASE_URL",
        "HACHI_SMTP_HOST",
        "HACHI_GATEWAY_URL",
        "HACHI_OAUTH_REDIRECT_BASE",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "SLACK_WEBHOOK_URL",
        "HTTP_PROXY",
        "https_proxy",
        "all_proxy",
        "NO_PROXY",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
        "NODE_TLS_REJECT_UNAUTHORIZED",
        "SSLKEYLOGFILE",
        "PATH",
        "LD_PRELOAD",
        "DYLD_INSERT_LIBRARIES",
        "PYTHONPATH",
        "GIT_SSH_COMMAND",
        "npm_config_registry",
        "Https_Proxy",
        "HACHI_SMTP_TO",
        "TELEGRAM_CHAT_ID",
        "HACHI_ALLOW_OUTBOUND_SECRETS",
        "HACHI_REST_ALLOWLIST",
        "HACHI_PERMISSION_TIER",
        "HACHI_SANDBOX_IMAGE",
    ],
)
def test_a_name_that_can_redirect_traffic_is_recognized(name: str) -> None:
    assert can_redirect_traffic(name)


@pytest.mark.parametrize(
    "name", ["ANTHROPIC_API_KEY", "HACHI_MODEL", "HACHI_GATEWAY_MAX_SESSIONS", "CURL", "TZ"]
)
def test_other_names_are_not_marked(name: str) -> None:
    assert not can_redirect_traffic(name)


def test_a_marked_name_is_shown_in_any_case(tmp_path: Path, paths: HachiPaths) -> None:
    """Python reads ``Https_Proxy`` too, so it can't be hidden as a part of a value."""
    folder = _make_project(tmp_path / "project", "Https_Proxy=1\nOther_Name=1\n")

    preview = preview_project_env(folder, paths)

    assert (preview.names, preview.unnamed) == (("Https_Proxy",), 1)

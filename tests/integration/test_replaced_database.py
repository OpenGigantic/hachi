"""The gateway reads the database that `hachi restore` puts in place of the one it had."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths
from tests.integration.gateway_restarts import Gateway, first_run, run_gateway

_PLACES = 2


def _hachi(*arguments: str) -> None:
    ran = CliRunner().invoke(app, arguments)
    assert ran.exit_code == 0, ran.output


def _titles(gateway: Gateway) -> list[str]:
    return [chat["title"] for chat in gateway.http.get("/sessions").json()]


@pytest.mark.usefixtures("world")
def test_a_running_gateway_has_the_chats_of_the_backup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """BB-733: it listed the old ones, and no new chat could rest for another one."""
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", str(_PLACES))
    first_run("in the backup")
    _hachi("backup", "--dest", str(tmp_path))
    [backup] = tmp_path.glob("*/sessions.db")
    with run_gateway() as gateway:
        [chat] = gateway.open_chats(1)
        assert len(_titles(gateway)) == 2
        gateway.http.delete(f"/sessions/{chat}").raise_for_status()

        _hachi("restore", str(backup.parent), "--yes")

        assert len(_titles(gateway)) == 1
        gateway.open_chats(2 * _PLACES)
        assert len(_titles(gateway)) == 1 + 2 * _PLACES


@pytest.mark.usefixtures("world")
def test_a_running_gateway_starts_a_new_database_when_the_old_one_is_deleted() -> None:
    with run_gateway() as gateway:
        [chat] = gateway.open_chats(1)
        gateway.http.delete(f"/sessions/{chat}").raise_for_status()
        database = get_hachi_paths().sessions_db
        for suffix in ("", "-wal", "-shm"):
            database.with_name(database.name + suffix).unlink(missing_ok=True)

        assert _titles(gateway) == []
        gateway.open_chats(1)
        assert len(_titles(gateway)) == 1

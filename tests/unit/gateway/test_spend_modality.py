"""Regression tests for voice modality attribution in the daily spend ledger and GET /spend."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from hachi.cli.gateway_runtime._providers import _ProvidersMixin
from hachi.core.llm import record_voice_usage, today_utc_str
from hachi.core.sessions import SessionStore


class _DummyRuntime(_ProvidersMixin):
    """Minimal runtime stub for testing _ProvidersMixin.get_spend."""

    def __init__(self, agent: object | None = None) -> None:
        import threading

        self._agents_lock = threading.Lock()
        self._agents = {"sess-1": agent} if agent is not None else {}


def _make_agent(text_cost: float = 0.02) -> MagicMock:
    agent = MagicMock()
    agent.snapshot_runtime_events.return_value = []
    agent.snapshot_usage.return_value = {"estimated_cost_usd": text_cost, "total_tokens": 100}
    snap = SimpleNamespace(estimated_cost_usd=text_cost, input_tokens=60, output_tokens=40)
    tracker = MagicMock()
    tracker.per_model_snapshot.return_value = {"claude-haiku-4-5": snap}
    tracker.per_feature_snapshot.return_value = {}
    agent.loop = SimpleNamespace(cost_tracker=tracker)
    return agent


def test_session_store_records_and_prunes_modality_spend(tmp_path) -> None:
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        store.record_daily_modality_cost("2026-06-22", "voice", 0.015)
        store.record_daily_modality_cost("2026-06-22", "voice", 0.005)
        store.record_daily_modality_cost("2026-06-22", "voice", 0.0)
        store.record_daily_modality_cost("2026-06-23", "voice", 0.03)

        assert store.get_daily_modality_spend("2026-06-22") == {"voice": 0.02}
        assert store.get_daily_modality_spend("2026-06-23") == {"voice": 0.03}
        assert store.get_daily_modality_spend("2026-06-24") == {}
    finally:
        store.shutdown()


def test_record_voice_usage_tags_voice_modality(tmp_path) -> None:
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        with patch("hachi.core.llm._cost._get_shared_session_store", return_value=store):
            cost = record_voice_usage("tts", "tts-1", 1000.0)

        assert cost > 0
        today = today_utc_str()
        assert abs(store.get_daily_spend(today) - cost) < 1e-9
        modalities = store.get_daily_modality_spend(today)
        assert abs(modalities["voice"] - cost) < 1e-9
    finally:
        store.shutdown()


def test_get_spend_includes_voice_modality_alongside_text(tmp_path) -> None:
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        store.record_daily_modality_cost(today_utc_str(), "voice", 0.015)
        runtime = _DummyRuntime(agent=_make_agent(text_cost=0.025))
        with (
            patch(
                "hachi.cli.gateway_runtime._providers.SessionStore",
                return_value=store,
            ),
            patch.object(store, "shutdown"),
            patch(
                "hachi.cli.gateway_runtime._providers.load_effective_config",
                return_value=SimpleNamespace(
                    provider=SimpleNamespace(model="claude-haiku-4-5"),
                    limits=SimpleNamespace(max_daily_cost_usd=None, max_turn_cost_usd=None),
                ),
            ),
        ):
            result = runtime.get_spend()

        assert result["modalities"] == {"text": 0.025, "voice": 0.015}
    finally:
        store.shutdown()


def test_get_spend_without_agent_includes_voice_modality(tmp_path) -> None:
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        store.record_daily_modality_cost(today_utc_str(), "voice", 0.008)
        runtime = _DummyRuntime(agent=None)
        with (
            patch(
                "hachi.cli.gateway_runtime._providers.SessionStore",
                return_value=store,
            ),
            patch.object(store, "shutdown"),
        ):
            result = runtime.get_spend()

        assert result["modalities"] == {"voice": 0.008}
    finally:
        store.shutdown()


def test_get_spend_reports_the_latest_session(isolated_hachi_home: Path) -> None:
    """BB-451: without a session id it was the oldest open session."""
    runtime = _DummyRuntime(agent=_make_agent(text_cost=0.01))
    runtime._agents["sess-2"] = _make_agent(text_cost=0.04)

    assert runtime.get_spend()["session"]["cost_usd"] == 0.04
    assert runtime.get_spend("sess-1")["session"]["cost_usd"] == 0.01

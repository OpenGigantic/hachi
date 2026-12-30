"""A fact isn't lost when the model provider fails for a while."""

from __future__ import annotations

import time
from collections.abc import Callable

from hachi.core.config import get_hachi_paths
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import SECRET, ModelServer, configure

_PATIENCE = 12.0


def _is_saved(text: str) -> bool:
    files = get_hachi_paths().memory_dir.glob("*.og")
    return any(text in path.read_text(encoding="utf-8") for path in files)


def test_a_fact_is_saved_once_the_provider_works_again(
    decoy: ModelServer, chosen: ModelServer, boot: Callable[[], AgentSession]
) -> None:
    """BB-1447: the job reported success after one failed call, and nothing tried again."""
    configure(chosen, "openai-compatible", "gpt-4o")
    chosen.fails_extraction = True

    boot().chat(SECRET)
    chosen.wait_for("extract_memory_nodes")
    chosen.fails_extraction = False

    give_up = time.monotonic() + _PATIENCE
    while not _is_saved(SECRET) and time.monotonic() < give_up:
        time.sleep(0.1)
    assert _is_saved(SECRET)

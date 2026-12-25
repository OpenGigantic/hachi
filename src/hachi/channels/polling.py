"""Run a polling channel: fetch its messages, route each one, and send the reply."""

from __future__ import annotations

from time import sleep
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.channels.base import ChannelAdapter, InboundMessage
    from hachi.channels.router import ChannelRouter

# The stage a reported error happened in: fetching messages, or routing and replying.
Stage = Literal["poll", "dispatch"]


def _ignore_message(_message: InboundMessage) -> None:
    return None


def _ignore_error(_stage: Stage, _error: Exception) -> None:
    return None


def run_polling(
    adapter: ChannelAdapter,
    router: ChannelRouter,
    *,
    interval: float,
    on_message: Callable[[InboundMessage], None] = _ignore_message,
    on_error: Callable[[Stage, Exception], None] = _ignore_error,
) -> None:
    """Poll the adapter until interrupted, routing each message and sending its reply.

    A message whose routing or reply fails is reported to ``on_error`` with the stage
    ``"dispatch"``, and the next message still runs; a poll that fails is reported with
    the stage ``"poll"`` and retried after ``interval``. KeyboardInterrupt stops the
    loop and propagates, so the caller can shut down.

    Args:
        adapter: The channel's adapter.
        router: Turns an inbound message into the agent's reply.
        interval: Seconds to wait between polls.
        on_message: Called with each inbound message before it is routed.
        on_error: Called with the stage and the error when a poll or a dispatch fails.
    """
    while True:
        try:
            for inbound in adapter.poll_once():
                on_message(inbound)
                try:
                    adapter.send(router.dispatch(inbound))
                except Exception as err:  # noqa: BLE001 - one failed reply must not stop the bot
                    on_error("dispatch", err)
            commit = getattr(adapter, "commit_offset", None)
            if callable(commit):
                commit()
        except Exception as err:  # noqa: BLE001 - a failed poll is retried after the interval
            on_error("poll", err)
        sleep(interval)

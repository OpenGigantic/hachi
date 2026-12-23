"""Answer a channel's messages in the background, several senders at a time."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING

from hachi.channels.base import InboundMessage, OutboundMessage
from hachi.integrations.messaging.inbox import Delivery

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.channels.base import ChannelAdapter
    from hachi.channels.router import ChannelRouter
    from hachi.integrations.messaging.inbox import Interruption, MessageInbox

logger = logging.getLogger(__name__)

# Each turn keeps an agent, its tools, and a model request busy on the user's machine.
MAX_PARALLEL_TURNS = 4
# How long a stop waits for the turns that it interrupted. They end within about a second,
# unless they wait for a tool or a new connection.
_STOP_SECONDS = 10.0

_NOT_SAVED = (
    "Hachi couldn't save your message, so it didn't start on it. Send it again in a moment."
)


@dataclass(frozen=True, slots=True, eq=False)
class _Task:
    """Something to do for one sender."""

    sender_id: str
    run: Callable[[], None]


class ChannelTurns:
    """Answers the messages of one channel from its own threads.

    Messages of one sender are answered in order, and senders don't wait for each other as
    long as a thread is free. Each message is recorded in the inbox before its turn starts,
    so a repeated delivery is ignored, also after a restart.
    """

    def __init__(
        self,
        adapter: ChannelAdapter,
        router: ChannelRouter,
        inbox: MessageInbox,
        on_error: Callable[[Exception], None],
    ) -> None:
        """Prepare the threads. :meth:`start` starts them.

        Args:
            adapter: Sends the answers.
            router: Decides who may write, and runs the turns.
            inbox: Remembers the accepted messages.
            on_error: Called from a thread when an answer can't be sent.
        """
        self._adapter = adapter
        self._router = router
        self._inbox = inbox
        self._on_error = on_error
        self._waiting: deque[_Task] = deque()
        self._busy_senders: set[str] = set()
        self._stopping = False
        self._changed = threading.Condition()
        self._threads = [
            threading.Thread(target=self._work, name=f"hachi-channel-turn-{number}", daemon=True)
            for number in range(MAX_PARALLEL_TURNS)
        ]

    def start(self) -> None:
        """Start the threads. They first tell senders what an earlier run left unfinished."""
        for interruption in self._inbox.interruptions():
            self._add(interruption.sender_id, partial(self._explain, interruption))
        for thread in self._threads:
            thread.start()

    def dispatch(self, message: InboundMessage) -> OutboundMessage | None:
        """Accept a message for a turn, and return at once.

        Returns:
            None when a thread sends the answer later, or when the message was delivered
            before. A reply to send now when there will be no turn, because the sender isn't
            allowed or the message can't be recorded.
        """
        if not self._router.is_allowed(message.sender_id):
            return self._router.dispatch(message)
        accepted = replace(message, message_id=message.message_id or uuid.uuid4().hex)
        try:
            delivery = self._inbox.accept(accepted.message_id, accepted.sender_id)
        except sqlite3.Error:
            logger.exception("Couldn't record a message from %s", message.channel)
            return OutboundMessage(message.channel, message.sender_id, _NOT_SAVED)
        if delivery is Delivery.NEW:
            self._add(accepted.sender_id, partial(self._answer, accepted))
        return None

    def stop(self, interrupt: Callable[[], None]) -> None:
        """Start no more turns, interrupt the running ones, and wait for the threads.

        A sender whose turn ends in time is told that it was stopped. The others, and those
        whose messages still wait, are told at the next start.

        Args:
            interrupt: Stops the turns that are running.
        """
        with self._changed:
            self._stopping = True
            self._changed.notify_all()
        interrupt()
        deadline = time.monotonic() + _STOP_SECONDS
        for thread in self._threads:
            if thread.is_alive():
                thread.join(max(0.0, deadline - time.monotonic()))

    def _add(self, sender_id: str, run: Callable[[], None]) -> None:
        with self._changed:
            self._waiting.append(_Task(sender_id, run))
            self._changed.notify()

    def _work(self) -> None:
        while task := self._next():
            try:
                task.run()
            except Exception as err:  # noqa: BLE001 - one failed answer must not end the thread
                self._on_error(err)
            finally:
                with self._changed:
                    self._busy_senders.discard(task.sender_id)
                    self._changed.notify_all()

    def _next(self) -> _Task | None:
        """Wait for a task whose sender has no other one running. None means stop."""
        with self._changed:
            while not self._stopping:
                for task in self._waiting:
                    if task.sender_id not in self._busy_senders:
                        self._waiting.remove(task)
                        self._busy_senders.add(task.sender_id)
                        return task
                self._changed.wait()
        return None

    def _explain(self, interruption: Interruption) -> None:
        notice = OutboundMessage(self._adapter.name, interruption.sender_id, interruption.notice())
        self._adapter.send(notice)
        self._inbox.settle(interruption)

    def _answer(self, message: InboundMessage) -> None:
        self._inbox.start(message.message_id)
        reply = (
            OutboundMessage(message.channel, message.sender_id, message.notice)
            if message.notice
            else self._router.dispatch(message)
        )
        self._adapter.send(reply)
        self._inbox.finish(message.message_id)

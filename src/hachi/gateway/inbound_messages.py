"""Answer the messages that chat services deliver to the generic inbound route."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from hachi.core.agent import read_ending
from hachi.core.security import guard_untrusted
from hachi.gateway.control_plane import GatewayUnavailableError
from hachi.gateway.schemas.channels import ChannelInboundRequest, ChannelInboundResponse
from hachi.integrations.messaging.inbox import Delivery, Interruption, MessageInbox

if TYPE_CHECKING:
    from hachi.gateway.control_plane import GatewayControlPlane


class InboundMessages:
    """Runs a turn for each inbound message, and only one for each message id."""

    def __init__(self, control_plane: GatewayControlPlane, inbox: MessageInbox) -> None:
        """Take the control plane that runs the turns, and the record of accepted messages."""
        self._control_plane = control_plane
        self._inbox = inbox

    def answer(
        self, channel: str, message: ChannelInboundRequest, owner_token_hash: str | None
    ) -> ChannelInboundResponse:
        """Answer one delivery of a message.

        Args:
            channel: The channel's name, as the caller gives it.
            message: The message. Without a ``message_id``, each delivery runs a turn.
            owner_token_hash: The caller's identity, for a session that this creates.

        Raises:
            GatewayUnavailableError: If the message id can't be saved. No turn was started.
        """
        if not message.message_id:
            return self._run(channel, message, owner_token_hash)
        accepted_as = f"{channel}:{message.message_id}"
        delivery = self._accept(accepted_as, message.sender_id)
        if delivery is Delivery.REPEATED:
            return _response(channel, message, "", duplicate=True)
        if delivery is Delivery.INTERRUPTED:
            notice = Interruption(message.sender_id, started=1).notice()
            return _response(channel, message, notice, duplicate=True)
        try:
            response = self._run(channel, message, owner_token_hash)
        except Exception:  # Any failure can come after the turn has already done something.
            self._inbox.give_up(accepted_as)
            raise
        self._inbox.finish(accepted_as)
        return response

    def _accept(self, accepted_as: str, sender_id: str) -> Delivery:
        try:
            return self._inbox.accept(accepted_as, sender_id)
        except sqlite3.Error as err:
            raise GatewayUnavailableError(
                f"The message id couldn't be saved, so Hachi didn't start on the message: {err}"
            ) from err

    def _run(
        self, channel: str, message: ChannelInboundRequest, owner_token_hash: str | None
    ) -> ChannelInboundResponse:
        # The text is framed as data even when it holds no sign of an injection, as in
        # ChannelRouter.
        source = f"channel:{channel} sender:{message.sender_id}"
        guarded_text, _flagged = guard_untrusted(message.text, source=source)
        result = self._control_plane.complete_chat(
            guarded_text,
            session_key=f"{channel}:{message.sender_id}",
            owner_token_hash=owner_token_hash,
        )
        return _response(channel, message, read_ending(result["response"]).as_one_text())


def _response(
    channel: str, message: ChannelInboundRequest, reply: str, *, duplicate: bool = False
) -> ChannelInboundResponse:
    return ChannelInboundResponse(
        channel=channel, recipient_id=message.sender_id, reply=reply, duplicate=duplicate
    )

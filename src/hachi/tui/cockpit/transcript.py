"""The lines of a chat transcript, and which turn each of them belongs to.

A turn is what Hachi does for one message. Its lines stay together, in the order in which
things happened: text, tool calls, and more text. More than one turn can be open, because
a person can send a message while Hachi still works on the one before.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from uuid import uuid4

from rich.text import Text

from hachi.tui.theme import AMBER, BORDER_MUTED, BRAND, DANGER, FOREGROUND, GREEN, MUTED, NAVY

_RULE = "━" * 40 + "\n"
_PREVIEW_CHARS = 80
_GLYPH_COLORS = {"✓": GREEN, "◐": AMBER, "⚠": DANGER, "✗": DANGER}


class TranscriptMessage:
    """One entry of the transcript, by ``you``, ``hachi``, or a ``tool``, or a ``note``."""

    __slots__ = ("is_streaming", "speaker", "text")

    def __init__(self, speaker: str, text: str, *, is_streaming: bool = False) -> None:
        self.speaker = speaker
        self.text = text
        self.is_streaming = is_streaming


@dataclass(eq=False, slots=True)
class ChatTurn:
    """What the chat knows about the turn that answers one message.

    Attributes:
        request_id: The key the message was sent with. The turn's first event repeats it.
        turn_id: The turn's name in the gateway, once it is known.
        answered: Set when the gateway has answered the message, or refused it.
        is_withdrawn: Whether the person stopped it, so a message that waits is not sent.
        is_over: Whether the turn has no events to come.
        has_final_text: Whether the reply holds the whole answer.
        is_ended: Whether every line of the turn is final.
        notice: Why there is no whole answer, once the chat shows it.
        lines: What the transcript shows of the turn, in order.
        running_tools: The lines of the tool calls that have not finished, with their tool.
    """

    request_id: str = field(default_factory=lambda: uuid4().hex)
    turn_id: str | None = None
    answered: threading.Event = field(default_factory=threading.Event)
    is_withdrawn: bool = False
    is_over: bool = False
    has_final_text: bool = False
    is_ended: bool = False
    notice: str = ""
    lines: list[TranscriptMessage] = field(default_factory=list)
    running_tools: list[tuple[str, TranscriptMessage]] = field(default_factory=list)


class Transcript:
    """The messages of a chat, in the order in which the screen shows them."""

    def __init__(self) -> None:
        self.messages: list[TranscriptMessage] = []

    def add(self, speaker: str, text: str) -> None:
        """Add a finished line at the end."""
        self.messages.append(TranscriptMessage(speaker, text))

    def open_reply(self, turn: ChatTurn) -> None:
        """Start an empty reply line for *turn*."""
        self._insert(turn, TranscriptMessage("hachi", "", is_streaming=True))

    def add_text(self, turn: ChatTurn, text: str) -> None:
        """Add streamed text to the reply of *turn*."""
        reply = self._reply(turn)
        if reply is None:
            self.open_reply(turn)
            reply = turn.lines[-1]
        reply.text += text

    def drop_text(self, turn: ChatTurn) -> None:
        """Take back what the reply line of *turn* says."""
        reply = self._reply(turn)
        if reply is not None:
            reply.text = ""

    def add_paragraph(self, turn: ChatTurn, text: str) -> None:
        """Add *text* to the reply of *turn*, below what it says already."""
        reply = self._reply(turn)
        self.add_text(turn, f"\n\n{text}" if reply is not None and reply.text else text)

    def add_card(self, turn: ChatTurn, text: str) -> None:
        """Add a card above the reply in progress, which goes on below it."""
        self._insert(turn, TranscriptMessage("tool", text), above_reply=True)

    def start_tool(self, turn: ChatTurn, name: str, details: str) -> None:
        """Show that a tool runs. What Hachi writes next is a new line below it."""
        line = TranscriptMessage("tool", _card("◐", name, details))
        reply = self._reply(turn)
        if reply is None or not reply.text or turn.has_final_text:
            self._insert(turn, line, above_reply=True)
        else:
            reply.is_streaming = False
            self._insert(turn, line)
            self.open_reply(turn)
        turn.running_tools.append((name, line))

    def finish_tool(self, turn: ChatTurn, name: str, preview: str) -> None:
        """Show that a tool has finished, on the line that said it runs."""
        for index, (running, line) in enumerate(turn.running_tools):
            if running == name:
                line.text = f"✓{line.text[1:]}"
                del turn.running_tools[index]
                return
        self.start_tool(turn, name, preview)
        _name, line = turn.running_tools.pop()
        line.text = f"✓{line.text[1:]}"

    def finish_text(self, turn: ChatTurn, answer: str, *, is_whole: bool) -> None:
        """Make *answer* the text that follows the turn's last tool call.

        Args:
            turn: The turn that the gateway answered.
            answer: What the model wrote last.
            is_whole: Whether every event of the turn has arrived, so its last line holds
                what the model wrote last and nothing else.
        """
        reply = self._reply(turn)
        written = reply.text.strip() if reply is not None else ""
        if reply is None or (written and not is_whole and not _is_part(written, answer)):
            if reply is not None:
                reply.is_streaming = False
            self.open_reply(turn)
            reply = turn.lines[-1]
        if not written.endswith(answer.strip()) or not written:
            reply.text = answer

    def close(self, turn: ChatTurn) -> None:
        """Make the lines of *turn* final. A tool that never reported back has no result."""
        for _name, line in turn.running_tools:
            line.text = f"✗ {line.text[2:]}  (not finished)"
        turn.running_tools.clear()
        turn.is_ended = True
        if self.has_text(turn):
            self._drop_empty_replies(turn)
        for line in turn.lines:
            line.is_streaming = False

    def stop_carets(self) -> None:
        """Make every line final, because Hachi writes nothing at the moment."""
        for message in self.messages:
            message.is_streaming = False

    def has_text(self, turn: ChatTurn) -> bool:
        """Return whether Hachi has written anything in *turn*."""
        return any(line.text for line in turn.lines if line.speaker == "hachi")

    def _drop_empty_replies(self, turn: ChatTurn) -> None:
        """Remove the reply lines of *turn* that stayed empty."""
        empty = [line for line in turn.lines if line.speaker == "hachi" and not line.text]
        for line in empty:
            turn.lines.remove(line)
            self.messages.remove(line)

    def _reply(self, turn: ChatTurn) -> TranscriptMessage | None:
        """Return the turn's reply line if nothing follows it, or None."""
        last = turn.lines[-1] if turn.lines else None
        return last if last is not None and last.speaker == "hachi" else None

    def _insert(
        self, turn: ChatTurn, line: TranscriptMessage, *, above_reply: bool = False
    ) -> None:
        """Put *line* at the end of the turn's lines, or above its last reply line."""
        reply = self._reply(turn) if above_reply else None
        if reply is not None:
            self.messages.insert(self.messages.index(reply), line)
            turn.lines.insert(-1, line)
            return
        after = self.messages.index(turn.lines[-1]) + 1 if turn.lines else len(self.messages)
        self.messages.insert(after, line)
        turn.lines.append(line)


def _is_part(written: str, answer: str) -> bool:
    """Return whether *written* is the start of *answer*, or ends with all of it."""
    return answer.startswith(written) or written.endswith(answer.strip())


def _card(glyph: str, name: str, details: str) -> str:
    """Return the text of a tool's line, with its details cut to one row."""
    shown = " ".join(details.split())
    if len(shown) > _PREVIEW_CHARS:
        shown = f"{shown[: _PREVIEW_CHARS - 1]}…"
    return f"{glyph} {name}  {shown}".rstrip()


def render_messages(messages: list[TranscriptMessage]) -> Text:
    """Return the transcript as styled text."""
    text = Text()
    for message in messages:
        if message.speaker == "you":
            text.append("you ▸", style=NAVY)
            text.append(f" {message.text}\n", style=FOREGROUND)
        elif message.speaker == "hachi":
            text.append("hachi ▸", style=BRAND)
            text.append(f" {message.text}", style=FOREGROUND)
            if message.is_streaming:
                text.append("█", style=BRAND)
            text.append("\n")
        elif message.speaker == "note":
            text.append(f"{message.text}\n", style=MUTED)
        else:
            color = _GLYPH_COLORS.get(message.text[:1], MUTED)
            text.append(_RULE, style=BORDER_MUTED)
            text.append(f"  {message.text}\n", style=color)
            text.append(_RULE, style=BORDER_MUTED)
    return text

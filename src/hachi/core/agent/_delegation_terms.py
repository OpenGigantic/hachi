"""What the code that delegates a task allows the sub-agent.

The terms travel in a context variable, because the function that runs a sub-agent is a
tool, and a tool's arguments come from the model.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.agent._shortened_text import REPORT_ANSWER_CHARS
from hachi.core.agent._tool_time import take_time

if TYPE_CHECKING:
    import threading
    from collections.abc import Iterator

DEFAULT_TIMEOUT_SECONDS = 300.0


@dataclass(frozen=True, slots=True)
class DelegationTerms:
    """The limits of one delegated task.

    Attributes:
        seconds: How long the sub-agent may work.
        answer_chars: How much of its answer the report shows.
        given_up: Set once nobody waits for the result.
    """

    seconds: float = DEFAULT_TIMEOUT_SECONDS
    answer_chars: int = REPORT_ANSWER_CHARS
    given_up: threading.Event | None = None

    def raise_if_given_up(self, event: str) -> None:
        """End the sub-agent's work at *event* of its loop if nobody waits for the result.

        A model call that is under way goes on, because it has to be paid for, and its exact
        cost is known only at its end (BB-385). The time limit still ends it.

        Raises:
            TimeoutError: Nobody waits for the result.
        """
        if self.given_up is not None and self.given_up.is_set() and event != "text_delta":
            raise TimeoutError("Nobody waits for this task any more")


_USUAL_TERMS = DelegationTerms()
_terms: ContextVar[DelegationTerms] = ContextVar("hachi.delegation_terms", default=_USUAL_TERMS)


def delegation_terms() -> DelegationTerms:
    """Return the terms for the tasks that this thread delegates."""
    return _terms.get()


def seconds_to_work() -> float:
    """Return how long a task that this thread delegates now may take.

    Code that sets its own terms keeps an eye on the time of the call itself. For any other
    task, this asks for the time, because the limit for every tool is shorter (BB-541).
    """
    terms = delegation_terms()
    return take_time(terms.seconds) if terms is _USUAL_TERMS else terms.seconds


@contextmanager
def delegate_on(terms: DelegationTerms) -> Iterator[None]:
    """Delegate the tasks inside this block, on this thread, on *terms*."""
    token = _terms.set(terms)
    try:
        yield
    finally:
        _terms.reset(token)

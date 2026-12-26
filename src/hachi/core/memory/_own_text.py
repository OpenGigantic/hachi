"""Tell what the user and Hachi said apart from text that came in from outside.

Recall, digests, and fact extraction all use these rules, because text that reaches one of
them comes back in later conversations.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.security import scan as guard_scan
from hachi.core.sessions import ATTACHED_FILE

if TYPE_CHECKING:
    from hachi.core.sessions import Turn

# An answer can repeat a web page, a file, or an email, and text planted there would come
# back in later conversations as if Hachi had said it. So an answer is recalled only when
# each tool of its turn is listed here, because these tools bring in no outside text.
_TOOLS_WITHOUT_OUTSIDE_TEXT = frozenset(
    {
        "cancel_schedule",
        "core_delete_memory",
        "core_delete_user_profile",
        "core_save_memory",
        "core_save_user_profile",
        "core_save_user_profile_structured",
        "create_schedule",
        "delete_schedule",
        "edit_file",
        "evaluate_math",
        "get_agent_config",
        "list_schedules",
        "list_skills",
        "notify_user",
        "set_agent_config",
        "use_tools",
        "write_excel_workbook",
        "write_file",
        "write_word_document",
    }
)


def is_own_text(turn: Turn) -> bool:
    """Return whether a message can be used in later conversations.

    It can when the user typed it, or when it is an answer that can't repeat text from
    outside: no tool or attached file had brought any into its session by then. The memory
    guard must pass it too, the user must not have taken it back, and the model must not have
    declined it.

    Args:
        turn: A message, with what its session had used by then.
    """
    if turn.is_forgotten or turn.is_declined:
        return False
    if turn.role == "user":
        is_own = turn.from_user
    else:
        is_own = (
            not turn.after_outside_text
            and turn.tools is not None
            and _TOOLS_WITHOUT_OUTSIDE_TEXT.issuperset(turn.tools)
        )
    if not is_own:
        return False
    is_safe, _ = guard_scan(without_files(turn.text))
    return is_safe


def without_files(message: str) -> str:
    """Cut a message after the name of its first attached file, before the file's text."""
    written, mark, attached = message.partition(ATTACHED_FILE)
    return written + mark + attached.partition("\n")[0]

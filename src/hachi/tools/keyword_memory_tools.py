"""Memory tools that work through the memory provider, over the ``.og`` memory files (BB-138).

Hachi saves facts to the ``.og`` memory files and searches them with the keyword
index, and on ``sqlite`` by vector too (ADR-0009). ``register_memory_tools``
registers the tool schemas; :func:`use_keyword_memory` points them at the memory
provider.
"""

from __future__ import annotations

import re
from functools import partial
from typing import TYPE_CHECKING, Any

from hachi.core.errors import HachiError
from hachi.core.memory import (
    LIMIT_REACHED,
    PROFILE_CATEGORIES,
    PROFILE_LIMIT,
    Profile,
    note_forgotten_fact,
    redact_text,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hachi.core.agent import ToolRegistry
    from hachi.core.memory import MemoryProvider
    from hachi.core.runtime.forgetting import Forgotten, Stores


_PROFILE_GROUPS: dict[str, Profile] = {"user_profile": "user", "agent_profile": "agent"}
_PROFILE_CATEGORIES: dict[Profile, str] = {"user": "preference", "agent": "directive"}


_NO_REMINDERS = (
    "Error: Nothing was saved, because the memory reminds nobody. For a reminder, call use_tools "
    "with the group 'schedule', and then create_schedule with the time."
)

# How models begin a sentence that asks for a reminder, which isn't a fact.
_ASKS_FOR_A_REMINDER = re.compile(
    r"(?:^|[.;!]\s+)(?:reminder(?: needed| request)?:|reminder should\b|set a reminder for\b)",
    re.IGNORECASE,
)

_REMINDERS_ELSEWHERE = (
    "Reminders aren't in the memory. To see them, call use_tools with the group 'schedule', and "
    "then list_schedules."
)


_MOST_MESSAGES = 10  # More than that seldom say the same.
_CHARS_SHOWN = 100


def _is_reminder(fact: Mapping[str, object]) -> bool:
    category = str(fact.get("category", "")).lower()
    # The category reminder_preferences is for a wish.
    is_tagged = "reminder" in category and not category.endswith(("preference", "preferences"))
    return is_tagged or bool(_ASKS_FOR_A_REMINDER.search(str(fact.get("content", ""))))


def save_facts(provider: MemoryProvider, facts: list[dict[str, Any]]) -> str:
    """Save facts to the memory files, as the ``core_save_memory`` tool.

    Args:
        provider: The keyword-only memory provider.
        facts: The tool's input: facts with ``content`` and an optional ``category``.

    Returns:
        A message for the model that says how many facts were saved, and why it
        stopped when the memory guard rejects a fact. Nothing is saved if one of them is a
        reminder, because the model would promise it to the user (BB-827).
    """
    if any(map(_is_reminder, facts)):
        return _NO_REMINDERS
    saved = 0
    for fact in facts:
        content = fact.get("content")
        if not content:
            continue
        result = provider.upsert(str(content), str(fact.get("category", "workspace_state")))
        if result.startswith("BLOCKED:"):
            return (
                f"Saved {saved} fact(s). Stopped because content was rejected by the "
                f"security scanner: {result}"
            )
        saved += 1
    if not saved:
        return "No facts provided."
    return f"Saved {saved} fact(s) to the memory files."


def save_fact(provider: MemoryProvider | None, text: str, *, category: str) -> dict[str, str]:
    """Save one fact to the memory files, for the memory API (BB-140).

    A fact for the ``user_profile`` or ``agent_profile`` group goes to that profile.

    Args:
        provider: The keyword-only memory provider, or None when the session has none.
        text: The fact to save.
        category: The API's group, such as ``user_profile``, or a category for a
            workspace fact.

    Returns:
        ``{"id": ...}`` for a saved fact, or an empty id and an ``error`` that says
        why it wasn't saved.
    """
    if provider is None:
        return {"id": "", "error": "long-term memory isn't available"}
    profile = _PROFILE_GROUPS.get(category)
    try:
        if profile is None:
            fact_id = provider.upsert(text, category)
        else:
            fact_id = provider.save_profile_fact(profile, text, _PROFILE_CATEGORIES[profile])
    except (HachiError, OSError) as exc:
        return {"id": "", "error": f"memory write failed: {exc}"}
    if fact_id == LIMIT_REACHED:
        return {"id": "", "error": f"the profile already holds {PROFILE_LIMIT} facts"}
    if fact_id.startswith("BLOCKED:"):
        return {"id": "", "error": f"the memory guard rejected the fact ({fact_id})"}
    return {"id": fact_id}


def save_user_profile(provider: MemoryProvider, facts: list[dict[str, Any]]) -> str:
    """Save facts to the user's profile, as the ``core_save_user_profile`` tool.

    Args:
        provider: The keyword-only memory provider.
        facts: The tool's input: facts with ``content`` and an optional ``category``.

    Returns:
        A message for the model that says how many facts were saved, and why it
        stopped when the profile is full or the memory guard rejects a fact.
    """
    saved = 0
    for fact in facts:
        content = fact.get("content")
        if not content:
            continue
        category = str(fact.get("category", "preference"))
        result = provider.save_profile_fact("user", str(content), category)
        if result == LIMIT_REACHED:
            return (
                f"Saved {saved} facts. Stopped because the user profile is full "
                f"({PROFILE_LIMIT}/{PROFILE_LIMIT} entries). Use core_search_user_profile "
                "to find outdated facts, then core_delete_user_profile to remove them "
                "before saving new ones."
            )
        if result.startswith("BLOCKED:"):
            return (
                f"Saved {saved} facts. Stopped because content was rejected by the "
                f"security scanner: {result}"
            )
        saved += 1
    if not saved:
        return "No facts provided."
    return f"Successfully saved {saved} user profile facts."


def save_structured_profile(provider: MemoryProvider, category: str, value: str) -> str:
    """Save a user profile fact under a profile category, as ``core_save_user_profile_structured``.

    Args:
        provider: The keyword-only memory provider.
        category: One of identity, preferences, routines, or knowledge; stored as the
            fact's category.
        value: The fact.

    Returns:
        A message for the model that says whether the fact was saved, and why not.
    """
    if category not in PROFILE_CATEGORIES:
        return f"Invalid category: {category!r}. Use one of {sorted(PROFILE_CATEGORIES)}."
    try:
        result = provider.save_profile_fact("user", value, category)
    except (HachiError, OSError) as exc:
        return f"Failed to save profile fact: {exc}"
    if result == LIMIT_REACHED:
        return (
            f"Profile is full ({PROFILE_LIMIT}/{PROFILE_LIMIT} entries). "
            "Use core_search_user_profile to find outdated facts and "
            "core_delete_user_profile to remove them before saving new ones."
        )
    if result.startswith("BLOCKED:"):
        return f"Content rejected by security scanner: {result}"
    return (
        f"Saved [{category}] profile fact (id: {result}). This will be recalled in future sessions."
    )


def search_user_profile(provider: MemoryProvider, query: str, top_k: int = 10) -> str:
    """Search the user's profile, as the ``core_search_user_profile`` tool.

    Args:
        provider: The keyword-only memory provider.
        query: The text to search for.
        top_k: The most results to return.

    Returns:
        The matching facts with their ids, one per line, or a message that none match.
    """
    results = provider.search_profile(query, top_k)
    if not results:
        return f"No user profile facts found for: '{query}'"
    used = provider.count_profile("user")
    lines = [f"User Profile ({used}/{PROFILE_LIMIT} slots used):"]
    lines += [f"- [{r['category']}] (ID: {r['id']}) {r['content']}" for r in results]
    return "\n".join(lines)


def delete_fact(provider: MemoryProvider, fact_id: str) -> str:
    """Delete a fact from the memory files, as the delete memory and profile tools.

    Args:
        provider: The keyword-only memory provider.
        fact_id: The fact's id, as search results show it. If no fact has it, these are words
            that past messages say, which then aren't used any more.

    Returns:
        A message for the model that says whether the fact was removed.
    """
    from hachi.core.runtime.forgetting import forget_fact, open_stores

    with open_stores(provider) as stores:
        forgotten = forget_fact(stores, fact_id)
        if forgotten is None:
            return _forget_words(stores, fact_id)
    note_forgotten_fact()
    result = f"Memory fact {fact_id} has been removed. It will not appear in future searches."
    if forgotten.kept:
        result += (
            f" The {forgotten.kept} message(s) that say it aren't used any more either, but"
            f" {_say_where(forgotten)}"
        )
    result += (
        f"\nIt said: {redact_text(forgotten.text)} If the user wants only a part of that "
        "forgotten, save the rest again."
    )
    for text in forgotten.copies:
        result += f"\nThis fact said the same and is gone too: {redact_text(text)}"
    return result + _list_what_is_left(forgotten)


def _forget_words(stores: Stores, words: str) -> str:
    """Forget the messages that say something that no fact says (BB-872)."""
    from hachi.core.runtime.forgetting import find_messages_about, forget_messages

    count = len(find_messages_about(stores, words))
    if count > _MOST_MESSAGES:
        return (
            f"Error: Nothing was changed. No memory fact has the ID {words}, and {count} messages "
            f"say {words!r}. Name it with more of the user's words."
        )
    forgotten = forget_messages(stores, words)
    if forgotten is None:
        return (
            f"No memory fact has the ID {words}, so nothing was changed. If you have just deleted "
            "one that said the same, this one went with it. Otherwise, use a whole ID from a "
            "search."
        )
    note_forgotten_fact()
    said = "\n".join(
        f"- {redact_text(message.text[:_CHARS_SHOWN])}" for message in forgotten.messages
    )
    return (
        f"No saved fact says {words!r}, but {forgotten.kept} message(s) did. They aren't used any "
        f"more, but {_say_where(forgotten)} If one of them also says something else, save that "
        f"again with core_save_memory:\n{said}{_list_what_is_left(forgotten)}"
    )


def _say_where(forgotten: Forgotten) -> str:
    """Return where the user can still read the messages, which has to follow "but"."""
    said = [*forgotten.messages, *forgotten.repeats]
    days = {f"{message.said_at.astimezone():%Y-%m-%d}" for message in said}
    return (
        f"the user can still read them in the conversations from {', '.join(sorted(days))}. "
        "Tell the user that, and that `hachi memory erase-forgotten` erases their text."
    )


def _list_what_is_left(forgotten: Forgotten) -> str:
    """Return the other facts of the message, those first that have a word of the forgotten one.

    Without that, a model deleted all of them (BB-854).
    """
    similar, others = [], []
    for name, text in forgotten.left.items():
        if name in forgotten.similar:
            similar.append(f"- (ID: {name}) {redact_text(text)}")
        else:
            others.append(f"- {redact_text(text)}")
    listed = ""
    if similar:
        listed += "\nSimilar facts from the same message are still saved:\n" + "\n".join(similar)
        listed += "\nDelete each one that also says what the user wants forgotten."
    if others:
        listed += "\nThese seem to be about something else. Keep them unless the user wants them"
        listed += " forgotten too:\n" + "\n".join(others)
    if forgotten.same:
        same = [f"- (ID: {name}) {redact_text(text)}" for name, text in forgotten.same.items()]
        listed += "\nThe same is still saved from another message:\n" + "\n".join(same)
        listed += "\nDelete that one too."
    return listed


def search_facts(provider: MemoryProvider, query: str, top_k: int = 5) -> str:
    """Search the memory files, as the ``core_search_memory`` tool.

    Args:
        provider: The keyword-only memory provider.
        query: The text to search for.
        top_k: The most results to return.

    Returns:
        The matching facts, one per line, or a message that nothing matched. It says where
        reminders are if the model could be looking for one (BB-837).
    """
    results = provider.search(query, top_k)
    if not results:
        nothing = f"No relevant memories found for query: '{query}'. {_REMINDERS_ELSEWHERE}"
        return nothing + _mention_messages(provider, query)
    lines = ["Found the following relevant memories:"]
    lines += [f"- [{r['category']}] (ID: {r['id']}) {r['content']}" for r in results]
    if "remind" in query.lower() or "schedule" in query.lower():
        lines.append(_REMINDERS_ELSEWHERE)
    return "\n".join(lines)


def _mention_messages(provider: MemoryProvider, words: str) -> str:
    """Return how to forget what only messages say, or an empty text if none says it."""
    from hachi.core.runtime.forgetting import find_messages_about, open_stores

    with open_stores(provider) as stores:
        count = len(find_messages_about(stores, words))
    if not count:
        return ""
    return (
        f" {count} past message(s) say it, though. If the user wants it forgotten, call "
        f"core_delete_memory with the fact_id {words!r}."
    )


def use_keyword_memory(registry: ToolRegistry, provider: MemoryProvider | None) -> None:
    """Point the registered memory and user profile tools at the keyword-only backend.

    Args:
        registry: The registry that already holds the memory tools.
        provider: The keyword-only memory provider, or None to leave the tools as
            they are.
    """
    if provider is None:
        return
    registry.update_handler("core_save_memory", partial(save_facts, provider))
    registry.update_handler("core_search_memory", partial(search_facts, provider))
    registry.update_handler("core_delete_memory", partial(delete_fact, provider))
    registry.update_handler("core_save_user_profile", partial(save_user_profile, provider))
    registry.update_handler("core_search_user_profile", partial(search_user_profile, provider))
    registry.update_handler("core_delete_user_profile", partial(delete_fact, provider))
    registry.update_handler(
        "core_save_user_profile_structured", partial(save_structured_profile, provider)
    )

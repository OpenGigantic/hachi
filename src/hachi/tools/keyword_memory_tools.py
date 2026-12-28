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
from hachi.core.storage import find_excerpt

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hachi.core.agent import ToolRegistry
    from hachi.core.memory import MemoryProvider
    from hachi.core.runtime.forgetting import Forgotten, Stores
    from hachi.core.sessions import Turn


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


_MOST_MESSAGES = 10
_STILL_KNOWN = (
    "Hachi still knows these. core_delete_memory can make Hachi forget these by their IDs too."
)
_MOST_LISTED = 40  # A long message can teach hundreds of facts.
_CHARS_SHOWN = 200
_MESSAGE_ID = re.compile(r"message:(\d{1,18})")
_LOOKS_LIKE_AN_ID = re.compile(r"\S*[:_-]\S*")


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
        fact_id: The fact's id, or that of a past message, as search results show it.

    Returns:
        A message for the model that says whether the fact was removed. Anything that isn't an
        id changes nothing, and gets a list of what it could mean (BB-897).
    """
    from hachi.core.runtime.forgetting import forget_fact, open_stores

    with open_stores(provider) as stores:
        if message := _MESSAGE_ID.fullmatch(fact_id.strip()):
            return _forget_message(stores, int(message[1]))
        forgotten = forget_fact(stores, fact_id)
        if forgotten is None:
            is_id = _LOOKS_LIKE_AN_ID.fullmatch(fact_id.strip())
            return _explain_id(stores, fact_id) if is_id else _refuse_words(stores, fact_id)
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
    return result + _list_what_is_left(forgotten) + _list_possible_repeats(forgotten)


def _forget_message(stores: Stores, message_id: int) -> str:
    """Forget what only a message says (BB-872)."""
    from hachi.core.runtime.forgetting import forget_message

    forgotten = forget_message(stores, message_id)
    if forgotten is None:
        return (
            f"No message that is still used has the ID message:{message_id}, so nothing was "
            "changed. A message that you have just deleted isn't used any more."
        )
    note_forgotten_fact()
    said = redact_text(" ".join(find_excerpt(forgotten.text, "", _CHARS_SHOWN).split()))
    return (
        f"message:{message_id} isn't used any more, but {_say_where(forgotten)} It said: {said}\n"
        "If it also says something that the user wants kept, save that with core_save_memory."
        f"{_list_what_is_left(forgotten)}"
    )


def _explain_id(stores: Stores, fact_id: str) -> str:
    """Say that no fact has an id, and name the one that has it in another file."""
    answer = (
        f"No memory fact has the ID {fact_id}, so nothing was changed. If you have just deleted "
        "one that said the same, this one went with it. Otherwise, use a whole ID from a search."
    )
    name = fact_id.strip().rpartition(":")[2]
    fact = stores.memory.read_fact(name)
    if fact is None or not fact.texts:
        return answer
    same = [
        f"- (ID: {found['id']}) {redact_text(found['content'])}"
        for found in stores.memory.search(fact.texts[0], _MOST_MESSAGES)
        if found["id"].rpartition(":")[2] == name
    ]
    return "\n".join([f"{answer} There is this one:", *same]) if same else answer


def _refuse_words(stores: Stores, words: str) -> str:
    """List what some words could mean, because they also fit what the user wants to keep."""
    from hachi.core.runtime.forgetting import is_about

    facts = [
        f"- (ID: {fact['id']}) {redact_text(fact['content'])}"
        for fact in stores.memory.search(words, _MOST_MESSAGES)
        if is_about(fact["content"], words)
    ]
    messages = _list_messages(stores, words)
    parts = [f"Error: Nothing was changed, because {words!r} isn't an ID."]
    if facts:
        parts += ["Facts with these words:", *facts]
    if messages:
        parts.append(messages)
    if facts or messages:
        parts.append(
            "Call core_delete_memory with the ID of each one that says what the user wants "
            "forgotten."
        )
    else:
        parts.append("No fact or past message has these words.")
    parts.append(_REMINDERS_ELSEWHERE)
    return "\n".join(parts)


def _list_messages(stores: Stores, words: str) -> str:
    """Return the past messages with some words and their ids, or an empty text."""
    from hachi.core.runtime.forgetting import find_messages_about, is_about
    from hachi.tools._past_messages import write_messages

    found = find_messages_about(stores, words)
    if not found:
        return ""
    shown = found[:_MOST_MESSAGES]
    counted = f"The newest {len(shown)} of {len(found)} past" if len(found) > len(shown) else "Past"

    def _introduce(turn: Turn) -> str:
        where = "" if is_about(turn.text, words) else ", the answer to it says it"
        return f"(ID: message:{turn.id}) {turn.said_at.astimezone():%Y-%m-%d}{where}"

    return f"{counted} messages with these words:\n" + redact_text(
        write_messages(shown, words, _CHARS_SHOWN, _introduce)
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
    if forgotten.same:
        same = [f"- (ID: {name}) {redact_text(text)}" for name, text in forgotten.same.items()]
        listed += "\nThe same words are still saved from another message:\n" + "\n".join(same)
        listed += "\nDelete each one that says what the user wants forgotten."
    if similar:
        listed += "\nSimilar facts from the same message are still saved:\n"
        listed += "\n".join(_shorten(similar))
        listed += "\nDelete each one that also says what the user wants forgotten."
    if others:
        listed += "\nThese seem to be about something else. Keep them unless the user wants them"
        listed += " forgotten too:\n" + "\n".join(_shorten(others))
    return listed


def _list_possible_repeats(forgotten: Forgotten) -> str:
    """Return the past messages that may say the forgotten fact in other words (BB-915)."""
    from hachi.tools._past_messages import write_messages

    if not forgotten.possible:
        return ""
    asked = {turn.id: message_id for message_id, turn in forgotten.possible}

    def _introduce(turn: Turn) -> str:
        speaker = "User" if turn.role == "user" else "You answered"
        return f"(ID: message:{asked[turn.id]}) {turn.said_at.astimezone():%Y-%m-%d} {speaker}"

    turns = [turn for _, turn in forgotten.possible]
    listed = write_messages(turns, forgotten.text, _CHARS_SHOWN, _introduce)
    return (
        f"\nThese past messages are still used and may say it in other words:\n"
        f"{redact_text(listed)}\nDelete each one that says what the user wants forgotten, by its "
        "ID. Keep those that are only about the same subject."
    )


def _shorten(lines: list[str]) -> list[str]:
    left = len(lines) - _MOST_LISTED
    return [*lines[:_MOST_LISTED], f"... and {left} more"] if left > 0 else lines


def search_facts(provider: MemoryProvider, query: str, top_k: int = 5) -> str:
    """Search the memory files, as the ``core_search_memory`` tool.

    Args:
        provider: The keyword-only memory provider.
        query: The text to search for.
        top_k: The most results to return.

    Returns:
        The matching facts, one per line. If none of them says it, the past messages that do
        (BB-872), and where reminders are, because the model could be looking for one (BB-837).
    """
    from hachi.core.runtime.forgetting import is_about, open_stores

    results = provider.search(query, top_k)
    lines = [f"No relevant memories found for query: '{query}'."]
    if results:
        lines = ["Found the following relevant memories:"]
        lines += [f"- [{r['category']}] (ID: {r['id']}) {r['content']}" for r in results]
    is_found = any(is_about(result["content"], query) for result in results)
    if not is_found or "remind" in query.lower() or "schedule" in query.lower():
        lines.append(_REMINDERS_ELSEWHERE)
    if not is_found:
        with open_stores(provider) as stores:
            messages = _list_messages(stores, query)
        if messages:
            lines += [messages, _STILL_KNOWN]
    return "\n".join(lines)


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

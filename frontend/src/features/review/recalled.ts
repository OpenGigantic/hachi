// What an answer recalled, in words for a person.

const PAST_MESSAGE = /^turn:\d+$/;
const PAST_CHAT = /^journal\/[^:\s]+:episode-\S+$/;

/**
 * Describes what the log of a turn says that it recalled.
 *
 * The log has the text of each fact, but only the id of a past message or of a past chat's
 * summary, so that their text goes away when you delete the chat.
 */
export function describeRecalled(hits: readonly string[]): string[] {
  const messages = hits.filter((hit) => PAST_MESSAGE.test(hit)).length;
  const chats = hits.filter((hit) => PAST_CHAT.test(hit)).length;
  const facts = hits.filter((hit) => !PAST_MESSAGE.test(hit) && !PAST_CHAT.test(hit));
  if (messages > 0) facts.push(`${messages} earlier ${messages === 1 ? 'message' : 'messages'}`);
  if (chats > 0) facts.push(`Summary of ${chats} earlier ${chats === 1 ? 'chat' : 'chats'}`);
  return facts;
}

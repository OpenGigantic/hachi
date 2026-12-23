// Splits a sent message into what the person wrote and the files they attached.
// The gateway puts the attached files below the person's words, as blocks for the model.

export interface SentMessage {
  text: string;
  attachments: { name: string }[];
}

const BLOCK = /\n?\[Attached (?:image|file): ([^\]]+)\]\n\(Use the \w+ tool with path:[^)]*\)/g;

/** Take the gateway's blocks for attached files out of a sent message, and return their names. */
export function splitSentMessage(message: string): SentMessage {
  const attachments: { name: string }[] = [];
  const text = message.replace(BLOCK, (_match, name: string) => {
    attachments.push({ name });
    return '';
  });
  return { text: text.trimEnd(), attachments };
}

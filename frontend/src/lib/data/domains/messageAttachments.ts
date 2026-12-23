// Splits a sent message into what the person wrote and the files they attached.
// The gateway puts the attached files below the person's words, as blocks for the model.

export interface SentMessage {
  text: string;
  attachments: { name: string }[];
}

interface Block {
  name: string;
  /** Where the text after the block starts. */
  end: number;
}

const BLOCK_START = /(?:^|\n)(?=\[Attached (?:image|file): )/g;
const HEADER = /\[Attached (?:image|file): ([^\n]+)\](?=\n|$)/y;
// Messages saved before BB-453 name a file without text like this.
const HEADER_WITHOUT_TEXT =
  /\[Attached file: ([^\n]+) \([^()\n]*\)\] \S (?:no extracted text yet|extraction pending)(?=\n|$)/y;
// What the gateway says about a file: how to look at it, why it has no text, or what is missing.
const NOTE = /\n\([^\n]*\)(?=\n|$)/y;
const CUT_NOTE = /\n\[truncated: [^\n]*\](?=\n|$)/y;
// The label around a file's text. Its marks have a random tag if the text has such a mark too.
const LABEL_START =
  /\n[^\n]*UNTRUSTED EXTERNAL CONTENT \([^\n]*\n<<<UNTRUSTED_CONTENT_BEGIN((?: [0-9a-f]+)?)>>>\n/y;

// The gateway saves the first 50,000 characters of a message, so it can end within a block.
const SAVED_CHARS = 50_000;
// The most characters that surround the text of a file in its block.
const MAX_FRAME_CHARS = 1_000;

/**
 * Take the attached files off the end of a sent message.
 *
 * Only a part that consists of the gateway's blocks up to the end of the message is taken
 * off, so words of the person that look like the start of a block stay.
 */
export function splitSentMessage(message: string): SentMessage {
  for (const start of message.matchAll(BLOCK_START)) {
    const attachments = readBlocks(message, start.index + start[0].length);
    if (attachments) return { text: message.slice(0, start.index).trimEnd(), attachments };
  }
  return { text: message.trimEnd(), attachments: [] };
}

function readBlocks(message: string, start: number): { name: string }[] | null {
  const found: { name: string }[] = [];
  let position = start;
  while (position < message.length) {
    const block = readBlock(message, position);
    if (!block) return isCutOff(message, position) ? found : null;
    found.push({ name: block.name });
    position = skip(/\s*/y, message, block.end);
  }
  return found;
}

function isCutOff(message: string, position: number): boolean {
  return message.length >= SAVED_CHARS && message.length - position < MAX_FRAME_CHARS;
}

function readBlock(message: string, start: number): Block | null {
  const old = matchAt(HEADER_WITHOUT_TEXT, message, start);
  if (old) return { name: old[1] ?? '', end: start + old[0].length };
  const header = matchAt(HEADER, message, start);
  if (!header) return null;
  const headerEnd = start + header[0].length;
  const textEnd = skipLabeledText(message, headerEnd);
  const end = skip(NOTE, message, skip(CUT_NOTE, message, textEnd));
  return end > headerEnd ? { name: header[1] ?? '', end } : null;
}

/** Return where the labeled text at `start` ends, or `start` if there is none. */
function skipLabeledText(message: string, start: number): number {
  const label = matchAt(LABEL_START, message, start);
  if (!label) return start;
  const mark = `\n<<<UNTRUSTED_CONTENT_END${label[1] ?? ''}>>>`;
  // An empty text leaves the two marks on neighboring lines, which share a line break.
  const end = message.indexOf(mark, start + label[0].length - 1);
  return end < 0 ? message.length : end + mark.length;
}

function skip(pattern: RegExp, message: string, start: number): number {
  return start + (matchAt(pattern, message, start)?.[0].length ?? 0);
}

function matchAt(pattern: RegExp, message: string, start: number): RegExpExecArray | null {
  pattern.lastIndex = start;
  return pattern.exec(message);
}

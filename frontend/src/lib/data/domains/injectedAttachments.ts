/** The gateway appends file headers after a blank line. Extracts can span several paragraphs. */
function fileName(block: string): string | undefined {
  // prose: off (literal gateway status messages)
  const pending = /^\[Attached file: (.+) \u2014 extraction pending\]$/.exec(block);
  if (pending) return pending[1];
  const missing = /^\[Attached file: (.+) \([^)]+\)\] \u2014 no extracted text yet$/.exec(block);
  // prose: on
  if (missing) return missing[1];
  return /^\[Attached file: (.+)\]\n/.exec(block)?.[1];
}

/** Recover the original prompt and attachment chips from a stored user turn. */
export function extractInjectedAttachments(text: string): {
  text: string;
  attachments: { name: string }[];
} {
  const attachments: { name: string }[] = [];
  if (!text.includes('[Attached file:') && !text.includes('[Attached image:')) {
    return { text: text.trimEnd(), attachments };
  }
  const prompt: string[] = [];
  const tool = /\n?\[Attached (?:image|file): ([^\]]+)\]\n\(Use the \w+ tool with path:[^)]*\)/g;
  let inExtract = false;
  for (const [index, block] of text.split(/\n\n(?=\[Attached (?:image|file): )/).entries()) {
    const file = index > 0 ? fileName(block) : undefined;
    if (file) {
      attachments.push({ name: file });
      inExtract = true;
      continue;
    }
    const cleaned = block.replace(tool, (_match, name: string) => {
      attachments.push({ name });
      return '';
    });
    if (!inExtract) prompt.push(cleaned);
  }
  return { text: prompt.join('\n\n').trimEnd(), attachments };
}

// Rules for telling Markdown emphasis from plain underscores.

/** Tell whether a match starts or ends with an underscore inside a word, as in `max_tokens`. */
export function isInsideWord(text: string, match: RegExpExecArray): boolean {
  const word = /[\p{L}\p{M}\p{N}_]/u;
  const end = match.index + match[0].length;
  return (
    match[0].startsWith('_') &&
    (word.test(text[match.index - 1] ?? '') || word.test(text[end] ?? ''))
  );
}

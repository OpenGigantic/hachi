// ---- syntax-highlight tokenizer (ported from prototype _ogTokens) ----
export interface TokenPart {
  text: string;
  color: string;
}

export function tokenize(line: string): TokenPart[] {
  const parts: TokenPart[] = [];
  const re = /("[^"]*"|@\w+|\b(?:node|pass|tools|budget|strategy|cite|required|max_subagents)\b)/g;
  let last = 0;
  for (const m of line.matchAll(re)) {
    if (m.index > last) {
      parts.push({ text: line.slice(last, m.index), color: 'var(--hachi-ink)' });
    }
    const tok = m[0];
    let color = 'var(--hachi-trust)';
    if (tok[0] === '"') color = 'var(--hachi-success-fg)';
    else if (tok[0] === '@') color = 'var(--hachi-muted)';
    parts.push({ text: tok, color });
    last = m.index + tok.length;
  }
  if (last < line.length) {
    parts.push({ text: line.slice(last), color: 'var(--hachi-ink)' });
  }
  if (parts.length === 0) {
    parts.push({ text: line || ' ', color: 'var(--hachi-ink)' });
  }
  return parts;
}

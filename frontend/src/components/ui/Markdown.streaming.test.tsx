// A reply that grows: it reads the same as one that is drawn at once, and what is settled in it
// isn't drawn again.

import { cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Markdown } from './Markdown';

/** How many elements the components have made. */
let made = 0;
vi.mock('react/jsx-dev-runtime', async (original) => {
  const runtime = await original<typeof import('react/jsx-dev-runtime')>();
  const jsxDEV: typeof runtime.jsxDEV = (...args) => {
    made += 1;
    return runtime.jsxDEV(...args);
  };
  return { ...runtime, jsxDEV };
});

const REPLY = `## A heading with **bold**

A first line with \`code\` and a [link](https://example.com)
and a second line.

- one
- two with **bold**
  - below two
  - and _more_
- three

1. first
2. second

| Name | State |
|---|---|
| a | **ready** |
| b | \`busy\` |

> quoted
> twice

\`\`\`python
def f(x):
    # a comment

    return "text", 42
\`\`\`

\`\`\`yaml
key:
  - name: "a"
\`\`\`

\`\`\`
no language
  at all
\`\`\`

---
The end.
`;

afterEach(cleanup);

describe('Markdown while a reply grows', () => {
  it('shows at each step what a fresh render of the same text shows', () => {
    const { container, rerender } = render(<Markdown text="" isStreaming />);

    for (let end = 4; end < REPLY.length; end += 4) {
      const text = REPLY.slice(0, end);
      rerender(<Markdown text={text} isStreaming />);
      const fresh = render(<Markdown text={text} isStreaming />);
      expect(container.innerHTML).toBe(fresh.container.innerHTML);
      fresh.unmount();
    }
    rerender(<Markdown text={REPLY} />);
    const fresh = render(<Markdown text={REPLY} />);
    expect(container.innerHTML).toBe(fresh.container.innerHTML);
  });

  describe('draws only its last part again', () => {
    beforeEach(() => {
      made = 0;
    });

    const row = (i: number) => `| **item ${i}** | \`tool_${i}\` | [docs](/${i}) |`;
    const count = 200;
    const each = (line: (i: number) => string) =>
      Array.from({ length: count }, (_, i) => line(i)).join('\n');

    it.each([
      ['code', `\`\`\`python\n${each((i) => `value_${i} = max(${i}, "text")`)}`],
      ['a table', `| A | B | C |\n|---|---|---|\n${each(row)}`],
      ['a list', each((i) => `- **point ${i}** with \`code\` and [docs](/${i})`)],
      ['paragraphs', each((i) => `**Part ${i}** has \`code\` and [docs](/${i}).\n`)],
    ])('in %s', (_name, text) => {
      const { rerender } = render(<Markdown text={text} isStreaming />);
      const atFirst = made;
      made = 0;

      rerender(<Markdown text={`${text}\nx`} isStreaming />);

      // One element for each part, to compare it, and the few that draw the last one.
      expect(atFirst).toBeGreaterThan(4 * count);
      expect(made).toBeLessThan(2.2 * count);
    });
  });
});

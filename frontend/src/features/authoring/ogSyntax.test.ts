import { describe, it, expect } from 'vitest';
import { tokenize } from './ogSyntax';

const INK = 'var(--hachi-ink)';
const KEYWORD = 'var(--hachi-trust)';
const STRING = 'var(--hachi-success-fg)';
const REFERENCE = 'var(--hachi-muted)';

describe('the .og syntax highlighter', () => {
  it('splits a line into keywords, quoted strings, references, and the rest', () => {
    expect(tokenize('  cite: "always" @memory.recall')).toEqual([
      { text: '  ', color: INK },
      { text: 'cite', color: KEYWORD },
      { text: ': ', color: INK },
      { text: '"always"', color: STRING },
      { text: ' ', color: INK },
      { text: '@memory', color: REFERENCE },
      { text: '.recall', color: INK },
    ]);
  });

  it('knows every .og keyword', () => {
    for (const word of [
      'node',
      'pass',
      'tools',
      'budget',
      'strategy',
      'cite',
      'required',
      'max_subagents',
    ]) {
      expect(tokenize(word)).toEqual([{ text: word, color: KEYWORD }]);
    }
  });

  it('matches whole words only', () => {
    expect(tokenize('nodes passed')).toEqual([{ text: 'nodes passed', color: INK }]);
  });

  it('keeps an empty line as one blank token, so the row keeps its height', () => {
    expect(tokenize('')).toEqual([{ text: ' ', color: INK }]);
  });
});

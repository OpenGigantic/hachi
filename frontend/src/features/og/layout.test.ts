import { describe, expect, it } from 'vitest';
import { shortLabel } from './layout';

describe('shortLabel', () => {
  it('drops a trailing .og suffix', () => {
    expect(shortLabel('brain.og')).toBe('brain');
  });

  it('leaves a name without .og as it is when it fits', () => {
    expect(shortLabel('brain')).toBe('brain');
  });

  it('keeps a name at the limit', () => {
    const name = 'a'.repeat(24);
    expect(shortLabel(name)).toBe(name);
    expect(shortLabel(`${name}.og`)).toBe(name);
  });

  it('cuts a longer name to the limit minus one and adds an ellipsis', () => {
    expect(shortLabel('a'.repeat(25))).toBe(`${'a'.repeat(23)}…`);
    expect(shortLabel('summarize_quarterly_customer_feedback_threads.og')).toBe(
      'summarize_quarterly_cus…',
    );
  });
});

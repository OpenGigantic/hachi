import { afterEach, describe, expect, it } from 'vitest';
import { applyTheme, migrateSaved } from './theme';

afterEach(() => document.documentElement.removeAttribute('data-theme'));

describe('migrateSaved', () => {
  it('moves settings from before the dark default to dark, once', () => {
    expect(migrateSaved({ theme: 'auto', operator: true }, 0)).toEqual({
      theme: 'dark',
      operator: true,
    });
    expect(migrateSaved({ theme: 'auto' }, 1)).toEqual({ theme: 'auto' });
  });

  it.each(['light', 'dark'] as const)('keeps a chosen %s theme', (theme) => {
    expect(migrateSaved({ theme }, 0)).toEqual({ theme });
  });
});

describe('applyTheme', () => {
  it('names the theme on the page, and leaves "auto" to the stylesheet', () => {
    applyTheme('light');
    expect(document.documentElement.getAttribute('data-theme')).toBe('light');
    applyTheme('auto');
    expect(document.documentElement.hasAttribute('data-theme')).toBe(false);
  });
});

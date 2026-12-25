import '@testing-library/jest-dom/vitest';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { useRef } from 'react';
import { useAutoGrow } from './useAutoGrow';

function Box({ text, maxHeight }: { text: string; maxHeight?: number }) {
  const ref = useRef<HTMLTextAreaElement>(null);
  useAutoGrow(ref, text, maxHeight);
  return <textarea ref={ref} aria-label="Box" value={text} readOnly />;
}

// jsdom lays nothing out, so each test sets the height the text would need.
function textNeeds(px: number): void {
  vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(px);
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('useAutoGrow', () => {
  it('sizes the box to its text', () => {
    textNeeds(120);
    render(<Box text="Three lines of text" />);

    expect(screen.getByRole('textbox', { name: 'Box' })).toHaveStyle({ height: '120px' });
  });

  it('stops growing at the cap', () => {
    textNeeds(300);
    render(<Box text="A long draft" maxHeight={140} />);

    expect(screen.getByRole('textbox', { name: 'Box' })).toHaveStyle({ height: '140px' });
  });

  it('resizes when the text changes', () => {
    textNeeds(24);
    const { rerender } = render(<Box text="One line" />);
    textNeeds(72);
    rerender(<Box text={'Now\nthree\nlines'} />);

    expect(screen.getByRole('textbox', { name: 'Box' })).toHaveStyle({ height: '72px' });
  });
});

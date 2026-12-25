import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { RoundIconButton } from './RoundIconButton';

afterEach(cleanup);

describe('RoundIconButton', () => {
  it('is named by its label and calls back when clicked', () => {
    const onClick = vi.fn();
    render(<RoundIconButton icon="plus" label="New chat" onClick={onClick} />);

    fireEvent.click(screen.getByRole('button', { name: 'New chat' }));

    expect(onClick).toHaveBeenCalledOnce();
  });

  it('takes focus when clicked, so a dialog it opens can give focus back', () => {
    render(<RoundIconButton icon="plus" label="New chat" onClick={() => undefined} />);
    const button = screen.getByRole('button', { name: 'New chat' });

    fireEvent.click(button);

    expect(document.activeElement).toBe(button);
  });

  it('shows a count only when there is one, without changing its name', () => {
    const { rerender } = render(
      <RoundIconButton icon="panel-right" label="Activity" badge={0} onClick={() => undefined} />,
    );
    expect(screen.getByRole('button', { name: 'Activity' }).textContent).toBe('');

    rerender(
      <RoundIconButton icon="panel-right" label="Activity" badge={3} onClick={() => undefined} />,
    );

    expect(screen.getByRole('button', { name: 'Activity' }).textContent).toBe('3');
  });

  it('says that it opens a dialog, and whether the dialog is open', () => {
    render(
      <RoundIconButton
        icon="panel-right"
        label="Activity"
        opensDialog
        isExpanded
        controls="sheet"
        onClick={() => undefined}
      />,
    );
    const button = screen.getByRole('button', { name: 'Activity' });

    expect(button.getAttribute('aria-haspopup')).toBe('dialog');
    expect(button.getAttribute('aria-expanded')).toBe('true');
    expect(button.getAttribute('aria-controls')).toBe('sheet');
  });
});

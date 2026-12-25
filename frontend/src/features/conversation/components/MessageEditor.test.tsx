import '@testing-library/jest-dom/vitest';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MessageEditor } from './MessageEditor';

function renderEditor(initialText = 'Find refurbished laptops') {
  const onSend = vi.fn<(text: string) => void>();
  const onCancel = vi.fn<() => void>();
  render(<MessageEditor initialText={initialText} onSend={onSend} onCancel={onCancel} />);
  const box = screen.getByRole('textbox', { name: 'Edited message' });
  return { box, onSend, onCancel };
}

function type(box: HTMLElement, text: string): void {
  fireEvent.change(box, { target: { value: text } });
}

afterEach(cleanup);

describe('MessageEditor', () => {
  it('starts with the message text, focused', () => {
    const { box } = renderEditor();

    expect(box).toHaveValue('Find refurbished laptops');
    expect(box).toHaveFocus();
  });

  it('sends the edited text with Enter', () => {
    const { box, onSend } = renderEditor();
    type(box, '  Find refurbished laptops under 30,000  ');

    fireEvent.keyDown(box, { key: 'Enter' });

    expect(onSend).toHaveBeenCalledWith('Find refurbished laptops under 30,000');
  });

  it('sends with the Send button', () => {
    const { box, onSend } = renderEditor();
    type(box, 'Find refurbished laptops under 30,000');

    fireEvent.click(screen.getByRole('button', { name: 'Send' }));

    expect(onSend).toHaveBeenCalledWith('Find refurbished laptops under 30,000');
  });

  it('does not send the message unchanged', () => {
    const { box, onSend } = renderEditor();

    fireEvent.keyDown(box, { key: 'Enter' });

    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
    expect(onSend).not.toHaveBeenCalled();
  });

  it('adds a new line with Shift+Enter instead of sending', () => {
    const { box, onSend } = renderEditor();
    type(box, 'Find refurbished laptops under 30,000');

    fireEvent.keyDown(box, { key: 'Enter', shiftKey: true });

    expect(onSend).not.toHaveBeenCalled();
  });

  it('leaves Enter to the input method while it composes', () => {
    const { box, onSend } = renderEditor();
    type(box, 'Find refurbished laptops under 30,000');

    expect(fireEvent.keyDown(box, { key: 'Enter', isComposing: true })).toBe(true);
    expect(onSend).not.toHaveBeenCalled();
  });

  it('cancels with Escape or the Cancel button', () => {
    const { box, onCancel } = renderEditor();

    fireEvent.keyDown(box, { key: 'Escape' });
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

    expect(onCancel).toHaveBeenCalledTimes(2);
  });

  it.each([
    ['empty', '   '],
    ['a slash command', '/model'],
  ])('does not send text that is %s', (_label, text) => {
    const { box, onSend } = renderEditor();
    type(box, text);

    fireEvent.keyDown(box, { key: 'Enter' });

    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
    expect(onSend).not.toHaveBeenCalled();
  });

  it('tells you, and screen readers, what an edit replaces and what stays', () => {
    const { box } = renderEditor();

    expect(box).toHaveAccessibleDescription(
      'Hachi removes this message and everything after it from the conversation. ' +
        'Anything it already did or saved to memory stays.',
    );
  });
});

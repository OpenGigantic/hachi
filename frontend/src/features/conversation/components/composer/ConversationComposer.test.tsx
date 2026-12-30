// Keyboard behavior of the composer: the slash-command menu and sending with Enter.

import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, type Mock, vi } from 'vitest';
import { useStore } from '../../../../lib/store/store';
import { ConversationComposer } from './ConversationComposer';
import { pickSlashItem, SLASH_ITEMS } from './useSlashMenu';

const original = useStore.getState();
let startTask: Mock<(text: string) => void>;
let openSessions: Mock<() => void>;

function renderComposer() {
  render(
    <ConversationComposer
      onOpenSessionsPicker={openSessions}
      onStartContinuous={() => {}}
      gatewayReady={false}
    />,
  );
  return screen.getByRole('textbox', { name: 'Message Hachi' });
}

function type(box: HTMLElement, text: string) {
  fireEvent.change(box, { target: { value: text } });
}

function press(box: HTMLElement, key: string) {
  fireEvent.keyDown(box, { key });
}

beforeEach(() => {
  startTask = vi.fn<(text: string) => void>();
  openSessions = vi.fn<() => void>();
  useStore.setState({ startTask, streaming: false, pendingAttachments: [] });
  useStore.getState().setComposer('');
});

afterEach(() => {
  cleanup();
  useStore.setState({
    startTask: original.startTask,
    stopStreaming: original.stopStreaming,
    streaming: false,
  });
  useStore.getState().setComposer('');
});

describe('ConversationComposer: sending', () => {
  it.each(['A draft', '/me'])('leaves Enter to the input method in %s', (draft) => {
    const box = renderComposer();
    type(box, draft);
    expect(fireEvent.keyDown(box, { key: 'Enter', isComposing: true })).toBe(true);
    expect(startTask).not.toHaveBeenCalled();
    expect(useStore.getState().composer).toBe(draft);
  });

  it('shows only the bar, with no hint under it', () => {
    const box = renderComposer();
    expect(screen.queryByText(/Type \/ for commands|Enter to send/)).toBeNull();
    type(box, 'Draft');
    expect(screen.queryByText(/Type \/ for commands|Enter to send/)).toBeNull();
  });

  it('adds a new line with Shift+Enter instead of sending', () => {
    const box = renderComposer();
    type(box, 'Draft');
    fireEvent.keyDown(box, { key: 'Enter', shiftKey: true });
    expect(startTask).not.toHaveBeenCalled();
  });

  it('sends the draft on Enter', () => {
    const box = renderComposer();
    type(box, 'Summarize my inbox');
    press(box, 'Enter');
    expect(startTask).toHaveBeenCalledWith('Summarize my inbox');
  });

  it('does not send a blank draft', () => {
    const box = renderComposer();
    type(box, '   ');
    press(box, 'Enter');
    expect(startTask).not.toHaveBeenCalled();
  });
});

describe('ConversationComposer: slash commands', () => {
  it('keeps focus in the draft after picking a command and clears the menu reference', () => {
    const box = renderComposer();
    box.focus();
    type(box, '/me');
    const item = screen.getByRole('option', { name: /memory/ });
    if (fireEvent.mouseDown(item)) item.focus();
    fireEvent.click(item);
    expect(document.activeElement).toBe(box);
    expect(useStore.getState().composer).toBe('/memory ');
    expect(box.hasAttribute('aria-controls')).toBe(false);
  });

  it('shows the matching commands while you type one', () => {
    const box = renderComposer();
    type(box, '/me');
    const menu = screen.getByRole('listbox', { name: 'Slash commands' });
    expect(menu.textContent).toContain('/memory');
    expect(menu.textContent).not.toContain('/model');
  });

  it('completes the highlighted command on Enter', () => {
    const box = renderComposer();
    type(box, '/me');
    press(box, 'Enter');
    expect(useStore.getState().composer).toBe('/memory ');
    expect(startTask).not.toHaveBeenCalled();
  });

  it('picks the first command when Enter arrives before the highlight is set', () => {
    expect(pickSlashItem(SLASH_ITEMS, -1)).toBe(SLASH_ITEMS[0]);
    expect(pickSlashItem(SLASH_ITEMS, 1)).toBe(SLASH_ITEMS[1]);
    expect(pickSlashItem([], 0)).toBeUndefined();
  });

  it('moves the highlight with the arrow keys', () => {
    const box = renderComposer();
    type(box, '/');
    press(box, 'ArrowDown');
    press(box, 'Enter');
    expect(useStore.getState().composer).toBe('/memory ');
  });

  it('turns Send into Stop while Hachi replies, in the same place', () => {
    const stopStreaming = vi.fn();
    useStore.setState({ stopStreaming });
    renderComposer();
    const send = screen.getByRole('button', { name: 'Send message' });

    act(() => useStore.setState({ streaming: true }));

    const stop = screen.getByRole('button', { name: 'Stop generating' });
    expect(stop).toBe(send);
    expect(screen.queryByRole('button', { name: 'Send message' })).toBeNull();
    fireEvent.click(stop);
    expect(stopStreaming).toHaveBeenCalledOnce();

    act(() => useStore.setState({ streaming: false }));

    expect(screen.getByRole('button', { name: 'Send message' })).toBe(send);
    expect(screen.queryByRole('button', { name: 'Stop generating' })).toBeNull();
  });

  it('opens the session picker for /sessions instead of inserting it', () => {
    const box = renderComposer();
    type(box, '/se');
    press(box, 'Enter');
    expect(openSessions).toHaveBeenCalledOnce();
    expect(useStore.getState().composer).toBe('');
  });

  it('leaves /sessions out where there is no picker to open, as on a phone (BB-50)', () => {
    render(<ConversationComposer onStartContinuous={() => {}} gatewayReady={false} />);
    const box = screen.getByRole('textbox', { name: 'Message Hachi' });
    type(box, '/');
    expect(screen.getByRole('option', { name: /^\/memory/ })).toBeTruthy();
    expect(screen.queryByRole('option', { name: /^\/sessions/ })).toBeNull();
  });

  it('sends a command with an argument on Enter (BB-200)', () => {
    const box = renderComposer();
    type(box, '/remember my dog is called Hachi');
    press(box, 'Enter');
    expect(startTask).toHaveBeenCalledWith('/remember my dog is called Hachi');
  });

  it('sends a completed command on Enter (BB-200)', () => {
    const box = renderComposer();
    type(box, '/me');
    press(box, 'Enter');
    press(box, 'Enter');
    expect(startTask).toHaveBeenCalledWith('/memory ');
  });

  it('hides the menu once the command is complete (BB-200)', () => {
    const box = renderComposer();
    type(box, '/model gpt');
    expect(screen.queryByRole('listbox', { name: 'Slash commands' })).toBeNull();
  });

  it('sends on Enter after Escape hides the menu (BB-200)', () => {
    const box = renderComposer();
    type(box, '/mo');
    press(box, 'Escape');
    expect(screen.queryByRole('listbox', { name: 'Slash commands' })).toBeNull();
    press(box, 'Enter');
    expect(startTask).toHaveBeenCalledWith('/mo');
  });
});

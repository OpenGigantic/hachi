// Keyboard behavior of the composer: the slash-command menu and sending with Enter.

import { afterEach, beforeEach, describe, expect, it, type Mock, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useStore } from '../../../../lib/store/store';
import { ConversationComposer } from './ConversationComposer';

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
  useStore.setState({ startTask: original.startTask });
  useStore.getState().setComposer('');
});

describe('ConversationComposer: sending', () => {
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

  it('moves the highlight with the arrow keys', () => {
    const box = renderComposer();
    type(box, '/');
    press(box, 'ArrowDown');
    press(box, 'Enter');
    expect(useStore.getState().composer).toBe('/memory ');
  });

  it('opens the session picker for /sessions instead of inserting it', () => {
    const box = renderComposer();
    type(box, '/se');
    press(box, 'Enter');
    expect(openSessions).toHaveBeenCalledOnce();
    expect(useStore.getState().composer).toBe('');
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

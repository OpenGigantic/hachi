import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ChatMessage } from '../../../lib/data/types';
import { MessageItem } from './MessageItem';

// jsdom has no Clipboard API, document.execCommand or speechSynthesis, so each test
// installs the ones it needs and removes them afterwards.
function installClipboard(writeText: (text: string) => Promise<void>): void {
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
}

function installExecCommand(execCommand: (command: string) => boolean): void {
  Object.defineProperty(document, 'execCommand', { value: execCommand, configurable: true });
}

function renderMessage(msg: ChatMessage): void {
  render(<MessageItem msg={msg} isLast={true} isStreaming={false} operator={false} />);
}

const yourMessage: ChatMessage = {
  id: 1,
  role: 'you',
  text: 'Find refurbished laptops with 16 GB of RAM',
  cards: [],
};

const hachiReply: ChatMessage = {
  id: 2,
  role: 'hachi',
  text: 'Here are three places to look.',
  cards: [],
};

afterEach(() => {
  cleanup();
  Reflect.deleteProperty(navigator, 'clipboard');
  Reflect.deleteProperty(document, 'execCommand');
  Reflect.deleteProperty(window, 'speechSynthesis');
});

describe('MessageItem copy', () => {
  it('lets you copy your own message', async () => {
    const writeText = vi.fn<(text: string) => Promise<void>>().mockResolvedValue(undefined);
    installClipboard(writeText);
    renderMessage(yourMessage);

    fireEvent.click(screen.getByRole('button', { name: 'Copy message' }));

    expect(await screen.findByRole('button', { name: 'Copied!' })).toBeVisible();
    expect(writeText).toHaveBeenCalledWith('Find refurbished laptops with 16 GB of RAM');
  });

  it('shows no copy button when your message is only attachments', () => {
    renderMessage({
      ...yourMessage,
      text: '',
      attachments: [{ name: 'specs.pdf', mediaType: 'application/pdf', size: 2048 }],
    });

    expect(screen.getByText('specs.pdf')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Copy message' })).toBeNull();
  });

  it('shows only icons under a reply, each named for screen readers', () => {
    Object.defineProperty(window, 'speechSynthesis', { value: {}, configurable: true });
    renderMessage(hachiReply);

    for (const name of ['Copy message', 'Read aloud']) {
      const button = screen.getByRole('button', { name });
      expect(button).toHaveTextContent(/^$/);
      expect(button.querySelector('svg')).not.toBeNull();
    }
  });

  it('copies a reply when the browser has no Clipboard API (BB-352)', async () => {
    const execCommand = vi.fn<(command: string) => boolean>().mockReturnValue(true);
    installExecCommand(execCommand);
    renderMessage(hachiReply);

    fireEvent.click(screen.getByRole('button', { name: 'Copy message' }));

    expect(await screen.findByRole('button', { name: 'Copied!' })).toBeVisible();
    expect(execCommand).toHaveBeenCalledWith('copy');
  });
});

describe('MessageItem edit', () => {
  it('shows only icons under your message, each named for screen readers', () => {
    render(
      <MessageItem
        msg={yourMessage}
        isLast={false}
        isStreaming={false}
        operator={false}
        onEdit={vi.fn()}
      />,
    );

    for (const name of ['Copy message', 'Edit message']) {
      const button = screen.getByRole('button', { name });
      expect(button).toHaveTextContent(/^$/);
      expect(button.querySelector('svg')).not.toBeNull();
    }
  });

  it('offers no Edit when the conversation cannot rewind to the message', () => {
    renderMessage(yourMessage);

    expect(screen.queryByRole('button', { name: 'Edit message' })).toBeNull();
  });

  it('edits your message in place and sends the new text', () => {
    const onEdit = vi.fn<(messageId: number, text: string) => void>();
    render(
      <MessageItem
        msg={yourMessage}
        isLast={false}
        isStreaming={false}
        operator={false}
        onEdit={onEdit}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Edit message' }));
    const box = screen.getByRole('textbox', { name: 'Edited message' });
    fireEvent.change(box, { target: { value: 'Find refurbished laptops under 30,000' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));

    expect(onEdit).toHaveBeenCalledWith(1, 'Find refurbished laptops under 30,000');
    expect(screen.queryByRole('textbox', { name: 'Edited message' })).toBeNull();
  });

  it('puts the message back and returns focus to Edit when you cancel', () => {
    render(
      <MessageItem
        msg={yourMessage}
        isLast={false}
        isStreaming={false}
        operator={false}
        onEdit={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Edit message' }));
    fireEvent.keyDown(screen.getByRole('textbox', { name: 'Edited message' }), { key: 'Escape' });

    expect(screen.getByText('Find refurbished laptops with 16 GB of RAM')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: 'Edited message' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Edit message' })).toHaveFocus();
  });

  it('closes the editor for good when Edit stops being offered', () => {
    const onEdit = vi.fn<(messageId: number, text: string) => void>();
    const { rerender } = render(
      <MessageItem
        msg={yourMessage}
        isLast={false}
        isStreaming={false}
        operator={false}
        onEdit={onEdit}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Edit message' }));

    // Hachi starts replying to something else, so editing isn't possible for now.
    rerender(<MessageItem msg={yourMessage} isLast={false} isStreaming={false} operator={false} />);
    expect(screen.queryByRole('textbox', { name: 'Edited message' })).toBeNull();

    rerender(
      <MessageItem
        msg={yourMessage}
        isLast={false}
        isStreaming={false}
        operator={false}
        onEdit={onEdit}
      />,
    );
    expect(screen.queryByRole('textbox', { name: 'Edited message' })).toBeNull();
  });
});

const forkableReply: ChatMessage = {
  ...hachiReply,
  replyTurn: {
    id: 'abcd1234',
    requestId: null,
    state: 'ended',
    earlierText: '',
    text: hachiReply.text,
    finalText: hachiReply.text,
    notice: '',
    isPlaced: true,
    attachmentIds: [],
  },
};

describe('MessageItem fork', () => {
  it('shows an icon-only Fork conversation button that passes the turn id', () => {
    const onFork = vi.fn();
    render(
      <MessageItem
        msg={forkableReply}
        isLast={true}
        isStreaming={false}
        operator={false}
        onFork={onFork}
      />,
    );

    const button = screen.getByRole('button', { name: 'Fork conversation' });
    expect(button).toHaveTextContent(/^$/);
    expect(button.querySelector('svg')).not.toBeNull();

    fireEvent.click(button);
    expect(onFork).toHaveBeenCalledWith('abcd1234');
  });

  it('hides Fork while streaming, on errors, or without a turn id', () => {
    const onFork = vi.fn();
    const { rerender } = render(
      <MessageItem
        msg={forkableReply}
        isLast={true}
        isStreaming={true}
        operator={false}
        onFork={onFork}
      />,
    );
    expect(screen.queryByRole('button', { name: 'Fork conversation' })).toBeNull();

    rerender(
      <MessageItem
        msg={{ ...forkableReply, error: true }}
        isLast={true}
        isStreaming={false}
        operator={false}
        onFork={onFork}
      />,
    );
    expect(screen.queryByRole('button', { name: 'Fork conversation' })).toBeNull();

    rerender(
      <MessageItem
        msg={hachiReply}
        isLast={true}
        isStreaming={false}
        operator={false}
        onFork={onFork}
      />,
    );
    expect(screen.queryByRole('button', { name: 'Fork conversation' })).toBeNull();
  });
});

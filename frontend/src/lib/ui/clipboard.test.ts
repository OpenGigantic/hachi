import { afterEach, describe, expect, it, vi } from 'vitest';
import { copyText } from './clipboard';

// jsdom has neither the Clipboard API nor document.execCommand, so each test
// installs the ones it needs and removes them afterwards.
function installClipboard(writeText: (text: string) => Promise<void>): void {
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
}

function installExecCommand(execCommand: (command: string) => boolean): void {
  Object.defineProperty(document, 'execCommand', { value: execCommand, configurable: true });
}

afterEach(() => {
  Reflect.deleteProperty(navigator, 'clipboard');
  Reflect.deleteProperty(document, 'execCommand');
});

describe('copyText', () => {
  it('writes through the Clipboard API when the browser has one', async () => {
    const writeText = vi.fn<(text: string) => Promise<void>>().mockResolvedValue(undefined);
    const execCommand = vi.fn<(command: string) => boolean>().mockReturnValue(true);
    installClipboard(writeText);
    installExecCommand(execCommand);

    await expect(copyText('hello')).resolves.toBe(true);
    expect(writeText).toHaveBeenCalledWith('hello');
    expect(execCommand).not.toHaveBeenCalled();
  });

  it('copies through a hidden text area when the Clipboard API is missing (BB-352)', async () => {
    let copiedValue: string | null = null;
    installExecCommand((command) => {
      const area = document.querySelector('textarea');
      copiedValue = command === 'copy' && area ? area.value : null;
      return true;
    });

    await expect(copyText('hello')).resolves.toBe(true);
    expect(copiedValue).toBe('hello');
    expect(document.querySelector('textarea')).toBeNull();
  });

  it('falls back to the text area when the Clipboard API refuses', async () => {
    installClipboard(
      vi.fn<(text: string) => Promise<void>>().mockRejectedValue(new Error('denied')),
    );
    const execCommand = vi.fn<(command: string) => boolean>().mockReturnValue(true);
    installExecCommand(execCommand);

    await expect(copyText('hello')).resolves.toBe(true);
    expect(execCommand).toHaveBeenCalledWith('copy');
  });

  it('returns focus to where it was after copying through the text area', async () => {
    const button = document.createElement('button');
    document.body.appendChild(button);
    button.focus();
    installExecCommand(() => true);

    await copyText('hello');

    expect(document.activeElement).toBe(button);
    button.remove();
  });

  it('reports failure when the browser has no copy command', async () => {
    await expect(copyText('hello')).resolves.toBe(false);
    expect(document.querySelector('textarea')).toBeNull();
  });

  it('reports failure when the copy command refuses', async () => {
    installExecCommand(() => false);

    await expect(copyText('hello')).resolves.toBe(false);
    expect(document.querySelector('textarea')).toBeNull();
  });
});

// Attaching files in the composer: the chip appears at once, then shows the upload's result.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useStore } from '../../../../lib/store/store';
import { ConversationComposer } from './ConversationComposer';

const files = vi.hoisted(() => ({
  uploadFile: vi.fn<(file: File, knownType?: string) => Promise<string>>(),
  getFileMeta: vi.fn(),
}));

const chat = vi.hoisted(() => ({
  startTaskLive: vi.fn<(text: string, id: number, attachmentIds?: string[]) => Promise<void>>(),
}));

vi.mock('../../../../lib/data/domains/chat', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../../lib/data/domains/chat')>();
  return { ...actual, startTaskLive: chat.startTaskLive };
});

vi.mock('../../../../lib/data/domains/files', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../../lib/data/domains/files')>();
  return { ...actual, uploadFile: files.uploadFile, getFileMeta: files.getFileMeta };
});

function renderComposer() {
  const { container } = render(
    <ConversationComposer
      onOpenSessionsPicker={() => {}}
      onStartContinuous={() => {}}
      gatewayReady={false}
    />,
  );
  const input = container.querySelector('input[type="file"]');
  if (!(input instanceof HTMLInputElement)) throw new Error('no file input');
  return input;
}

function choose(input: HTMLInputElement, list: File[]) {
  fireEvent.change(input, { target: { files: list } });
}

beforeEach(() => {
  files.uploadFile.mockReset();
  files.getFileMeta.mockReset();
  chat.startTaskLive.mockReset().mockResolvedValue(undefined);
  useStore.setState({
    composer: '',
    dataMode: 'live',
    messages: [],
    pendingAttachments: [],
    streaming: false,
  });
});

afterEach(() => {
  cleanup();
  useStore.setState({ pendingAttachments: [] });
  vi.restoreAllMocks();
});

describe('ConversationComposer: attachments', () => {
  it('shows the full upload error and recovery instructions without hovering', async () => {
    const reason = 'This file exceeds the upload limit for this workspace.';
    files.uploadFile.mockRejectedValue(new Error(reason));
    const input = renderComposer();
    await act(async () => choose(input, [new File(['x'], 'large.txt')]));

    expect(screen.getByText(reason)).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('Remove failed attachments');
    fireEvent.click(screen.getByRole('button', { name: 'Remove large.txt' }));
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('says why Hachi cannot read a file and still lets you send it (BB-453)', async () => {
    files.uploadFile.mockResolvedValue('sha-pdf');
    files.getFileMeta.mockResolvedValue({
      name: 'lease.pdf',
      media_type: 'application/pdf',
      size: 42,
      problem:
        "Hachi can't read PDF files yet. Run `uv tool install 'hachi-og[files]'` and restart Hachi.",
    });
    const input = renderComposer();
    await act(async () => choose(input, [new File(['%PDF'], 'lease.pdf')]));

    expect(screen.getByRole('status').textContent).toContain("Hachi can't read PDF files yet.");
    expect(screen.getByText("uv tool install 'hachi-og[files]'").tagName).toBe('CODE');
    expect(screen.getByText("Hachi can't read this")).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Send message' })).toHaveProperty('disabled', false);

    fireEvent.click(screen.getByRole('button', { name: 'Remove lease.pdf' }));
    expect(screen.queryByText(/restart Hachi/)).toBeNull();
  });

  it('lets you pick a file of any type (BB-453)', () => {
    expect(renderComposer().accept).toBe('');
  });

  it('shows the chip while uploading, then the stored file', async () => {
    let finish: (id: string) => void = () => {};
    files.uploadFile.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    files.getFileMeta.mockResolvedValue({
      name: 'notes.md',
      media_type: 'text/markdown',
      size: 42,
    });
    const input = renderComposer();

    choose(input, [new File(['# hi'], 'notes.md', { type: 'text/markdown' })]);
    const [pending] = useStore.getState().pendingAttachments;
    expect(pending).toMatchObject({ name: 'notes.md', uploading: true });
    expect(files.uploadFile).toHaveBeenCalledWith(expect.any(File), 'text/markdown');
    expect(screen.getByTitle('Attach a file').hasAttribute('disabled')).toBe(true);

    await act(async () => finish('sha-123'));
    const [done] = useStore.getState().pendingAttachments;
    expect(done).toMatchObject({ fileId: 'sha-123', uploading: false, size: 42 });
    expect(screen.getByTitle('Attach a file').hasAttribute('disabled')).toBe(false);
  });

  it('keeps Attach and Send disabled until both uploads finish', async () => {
    let finishFirst: (id: string) => void = () => {};
    let finishSecond: (id: string) => void = () => {};
    files.uploadFile
      .mockReturnValueOnce(
        new Promise((resolve) => {
          finishFirst = resolve;
        }),
      )
      .mockReturnValueOnce(
        new Promise((resolve) => {
          finishSecond = resolve;
        }),
      );
    files.getFileMeta.mockResolvedValue(null);
    const input = renderComposer();
    choose(input, [new File(['one'], 'one.txt'), new File(['two'], 'two.txt')]);
    await act(async () => finishFirst('sha-one'));

    expect(screen.getByTitle('Attach a file')).toHaveProperty('disabled', true);
    const send = screen.getByRole('button', { name: 'Send message' });
    expect(send).toHaveProperty('disabled', true);
    fireEvent.keyDown(screen.getByRole('textbox', { name: 'Message Hachi' }), { key: 'Enter' });
    expect(chat.startTaskLive).not.toHaveBeenCalled();

    await act(async () => finishSecond('sha-two'));
    expect(screen.getByTitle('Attach a file')).toHaveProperty('disabled', false);
    expect(send).toHaveProperty('disabled', false);
    fireEvent.click(send);
    expect(chat.startTaskLive).toHaveBeenCalledWith('', expect.any(Number), ['sha-one', 'sha-two']);
    expect(useStore.getState().messages[0]?.attachments?.map((file) => file.name)).toEqual([
      'one.txt',
      'two.txt',
    ]);
  });

  it('keeps a failed file in the draft until it is removed', async () => {
    files.uploadFile.mockRejectedValue(new Error('File is too large'));
    const input = renderComposer();
    const textbox = screen.getByRole('textbox', { name: 'Message Hachi' });
    fireEvent.change(textbox, { target: { value: 'Please read this' } });
    await act(async () => choose(input, [new File(['x'], 'big.zip')]));

    const send = screen.getByRole('button', { name: 'Send message' });
    expect(send).toHaveProperty('disabled', true);
    act(() => useStore.getState().startTask('Please read this'));
    expect(chat.startTaskLive).not.toHaveBeenCalled();
    expect(useStore.getState().pendingAttachments).toHaveLength(1);
    expect(textbox).toHaveProperty('value', 'Please read this');

    fireEvent.click(screen.getByRole('button', { name: /remove/i }));
    expect(send).toHaveProperty('disabled', false);
    fireEvent.click(send);
    expect(chat.startTaskLive).toHaveBeenCalledWith('Please read this', expect.any(Number), []);
    expect(useStore.getState().messages[0]?.attachments).toEqual([]);
  });

  it('does not dispatch directly while an upload is pending', async () => {
    let finish: (id: string) => void = () => {};
    files.uploadFile.mockReturnValue(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    files.getFileMeta.mockResolvedValue(null);
    const input = renderComposer();
    choose(input, [new File(['one'], 'one.txt')]);

    act(() => useStore.getState().startTask('Please read this'));
    expect(chat.startTaskLive).not.toHaveBeenCalled();
    expect(useStore.getState().pendingAttachments).toHaveLength(1);
    await act(async () => finish('sha-one'));
  });

  it('marks the chip when the upload fails', async () => {
    files.uploadFile.mockRejectedValue(new Error('File is too large'));
    const input = renderComposer();

    await act(async () => choose(input, [new File(['x'], 'big.zip')]));
    const [failed] = useStore.getState().pendingAttachments;
    expect(failed).toMatchObject({ name: 'big.zip', uploading: false, error: 'File is too large' });
  });

  it('removes a chip when you dismiss it', async () => {
    files.uploadFile.mockRejectedValue(new Error('nope'));
    const input = renderComposer();
    await act(async () => choose(input, [new File(['x'], 'a.txt', { type: 'text/plain' })]));

    fireEvent.click(screen.getByRole('button', { name: /remove/i }));
    expect(useStore.getState().pendingAttachments).toEqual([]);
  });

  it('lets go of the preview of an image once the message is sent (BB-1467)', async () => {
    const kept = new Set<string>();
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => {
      const url = `blob:${kept.size + 1}`;
      kept.add(url);
      return url;
    });
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation((url) => void kept.delete(url));
    files.uploadFile.mockResolvedValueOnce('sha-a').mockResolvedValueOnce('sha-b');
    files.getFileMeta.mockResolvedValue(null);
    const input = renderComposer();
    const images = ['a.png', 'b.png'].map((name) => new File(['x'], name, { type: 'image/png' }));
    await act(async () => choose(input, images));
    expect(kept.size).toBe(2);

    act(() => useStore.getState().startTask('Look at these'));

    expect(chat.startTaskLive).toHaveBeenCalledOnce();
    expect(kept.size).toBe(0);
  });
});

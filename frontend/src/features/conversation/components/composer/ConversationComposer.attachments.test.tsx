// Attaching files in the composer: the chip appears at once, then shows the upload's result.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useStore } from '../../../../lib/store/store';
import { ConversationComposer } from './ConversationComposer';

const files = vi.hoisted(() => ({
  uploadFile: vi.fn<(file: File, knownType?: string) => Promise<string>>(),
  getFileMeta: vi.fn(),
}));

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
  useStore.setState({ pendingAttachments: [], streaming: false });
});

afterEach(() => {
  cleanup();
  useStore.setState({ pendingAttachments: [] });
});

describe('ConversationComposer: attachments', () => {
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
});

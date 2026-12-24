// Edit mode must let a provider's kind be changed, including a Gemini primary
// configured during onboarding, and must not carry the old provider's model.

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { probeProvider } from '../data';
import { AddProviderDialog } from './AddProviderDialog';

vi.mock('../data', () => ({
  probeProvider: vi.fn(() => Promise.resolve({ ok: false, detail: '', models: [] })),
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('Provider dialog controls (BB-289)', () => {
  it('distinguishes removing a header from closing the dialog', () => {
    const onClose = vi.fn();
    render(<AddProviderDialog isEditing={false} onSave={vi.fn()} onClose={onClose} />);
    fireEvent.click(screen.getByRole('button', { name: 'OpenAI / compatible' }));
    fireEvent.click(screen.getByRole('button', { name: 'Advanced' }));
    fireEvent.click(screen.getByRole('button', { name: /Add header/ }));

    const remove = screen.getByRole('button', { name: 'Remove header' });
    expect(remove.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
    fireEvent.click(remove);
    expect(screen.queryByRole('textbox', { name: 'Header name' })).toBeNull();
    expect(onClose).not.toHaveBeenCalled();

    const close = screen.getByRole('button', { name: 'Close' });
    expect(close.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
    fireEvent.click(close);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('exposes the selected service and whether Advanced is open', () => {
    render(<AddProviderDialog isEditing={false} onSave={vi.fn()} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Gemini' }));
    expect(screen.getByRole('button', { name: 'Gemini', pressed: true })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Anthropic', pressed: false })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Advanced', expanded: false }));
    expect(screen.getByRole('button', { name: 'Advanced', expanded: true })).toBeTruthy();
  });
});

describe('AddProviderDialog edit mode: provider kind and model switching', () => {
  it('offers Gemini and lets an editing primary provider switch kind and model', async () => {
    const onSave = vi.fn(() => Promise.resolve());
    render(
      <AddProviderDialog
        isEditing
        initial={{
          name: '__primary__',
          kind: 'gemini',
          model: 'gemini-2.0-flash',
          base_url: '',
          allowed_models_raw: '',
          headers: [],
        }}
        onSave={onSave}
        onClose={() => {}}
      />,
    );

    expect(screen.getByRole('heading', { name: 'Edit primary provider' })).toBeTruthy();
    expect(screen.getByRole('textbox', { name: 'Name' })).toHaveProperty(
      'value',
      'Primary provider',
    );
    expect(screen.getByRole('button', { name: /Gemini/i })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /Anthropic/i }));

    const modelInput = screen.getByLabelText(/Default model/i);
    expect((modelInput as HTMLInputElement).value).toBe('');

    fireEvent.change(modelInput, { target: { value: 'claude-haiku-4-5' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));

    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave).toHaveBeenCalledWith(
      '__primary__',
      expect.objectContaining({ kind: 'anthropic', model: 'claude-haiku-4-5' }),
    );
  });
});

describe('Provider dialog keeps what belongs to a server with that server (BB-620)', () => {
  const ownServer = {
    name: '__primary__',
    kind: 'openai-compatible',
    model: 'mine',
    base_url: 'http://127.0.0.1:1234/v1',
    allowed_models_raw: 'mine, other',
    headers: [{ id: 'saved', key: 'X-Tenant', value: '***' }],
  };
  const fresh = { base_url: null, headers: {}, api_key: 'groq-key' };

  function edit(initial: typeof ownServer, onSave = vi.fn(() => Promise.resolve())) {
    render(<AddProviderDialog isEditing initial={initial} onSave={onSave} onClose={() => {}} />);
    return onSave;
  }
  const typeKey = (value: string) =>
    fireEvent.change(screen.getByLabelText(/^API key/), { target: { value } });

  it('tests and saves another service without the old address, headers, or model list', async () => {
    const onSave = edit(ownServer);
    typeKey('key-for-my-server');
    fireEvent.click(screen.getByRole('button', { name: 'Groq' }));
    expect(screen.getByLabelText(/^API key/)).toHaveProperty('value', '');
    typeKey('groq-key');

    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
    await waitFor(() => expect(probeProvider).toHaveBeenCalledTimes(1));
    expect(probeProvider).toHaveBeenCalledWith(expect.objectContaining({ kind: 'groq', ...fresh }));

    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave).toHaveBeenCalledWith(
      '__primary__',
      expect.objectContaining({ kind: 'groq', allowed_models: [], ...fresh }),
    );
  });

  it('offers the usual address of a local service, not the one of the old server', () => {
    edit(ownServer);
    fireEvent.click(screen.getByRole('button', { name: 'Ollama (local)' }));
    expect(screen.getByLabelText('Base URL')).toHaveProperty('value', 'http://localhost:11434');
  });

  it('brings the saved values back when the person returns to the saved service', async () => {
    const onSave = edit(ownServer);
    fireEvent.click(screen.getByRole('button', { name: 'Groq' }));
    fireEvent.click(screen.getByRole('button', { name: 'OpenAI / compatible' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));

    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave).toHaveBeenCalledWith('__primary__', {
      kind: 'openai-compatible',
      model: 'mine',
      base_url: 'http://127.0.0.1:1234/v1',
      allowed_models: ['mine', 'other'],
      headers: { 'X-Tenant': '***' },
      api_key: undefined,
    });
  });

  it('shows a saved address of a service that usually has its own', () => {
    edit({ ...ownServer, kind: 'groq' });
    const address = screen.getByLabelText('Base URL');
    expect(address).toHaveProperty('value', 'http://127.0.0.1:1234/v1');
    fireEvent.change(address, { target: { value: '' } });
    expect(screen.getByLabelText('Base URL')).toBeTruthy();
  });
});

describe('AddProviderDialog names (BB-635)', () => {
  it('suggests a name that no provider has', () => {
    render(
      <AddProviderDialog
        isEditing={false}
        takenNames={['__primary__', 'anthropic', 'groq', 'groq-2']}
        onSave={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    const name = screen.getByRole('textbox', { name: 'Name' });
    expect(name).toHaveProperty('value', 'anthropic-2');

    fireEvent.click(screen.getByRole('button', { name: 'Groq' }));
    expect(name).toHaveProperty('value', 'groq-3');

    fireEvent.click(screen.getByRole('button', { name: 'DeepSeek' }));
    expect(name).toHaveProperty('value', 'deepseek');
  });

  it('stays open with the reason when the name is taken', async () => {
    const reason = 'There is already a provider named groq. Choose another name, or edit it.';
    const onClose = vi.fn();
    render(
      <AddProviderDialog
        isEditing={false}
        onSave={vi.fn(() => Promise.reject(new Error(reason)))}
        onClose={onClose}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Groq' }));
    fireEvent.click(screen.getByRole('button', { name: /^(Add|Save)/ }));

    expect(await screen.findByText(reason)).toBeTruthy();
    expect(onClose).not.toHaveBeenCalled();
  });
});

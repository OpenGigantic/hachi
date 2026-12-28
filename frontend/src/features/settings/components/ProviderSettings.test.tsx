// Changing the routing default model must move capability rows that inherited it,
// otherwise saving the panel pins every capability to the previous model.

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../../lib/data/client';
import ProviderSettings from './ProviderSettings';

const api = vi.hoisted(() => ({
  getProviders: vi.fn(),
  getRouting: vi.fn(),
  listAllModels: vi.fn(),
  setRouting: vi.fn(),
  removeProvider: vi.fn(),
  testConnection: vi.fn(),
}));

vi.mock('../data', () => ({
  getProviders: api.getProviders,
  getRouting: api.getRouting,
  listAllModels: api.listAllModels,
  setRouting: api.setRouting,
  addProvider: vi.fn(),
  updateProvider: vi.fn(),
  removeProvider: api.removeProvider,
  testConnection: api.testConnection,
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('Provider connection status (BB-289)', () => {
  it('counts providers without claiming they are connected and names the primary service', async () => {
    api.getProviders.mockResolvedValue({
      providers: [
        { name: '__primary__', kind: 'anthropic', configured: false },
        { name: 'Local machine', kind: 'ollama', configured: true },
      ],
    });
    api.getRouting.mockResolvedValue({ default_model: '', capabilities: [] });
    api.listAllModels.mockResolvedValue({ __primary__: ['claude-haiku-4-5'] });

    render(<ProviderSettings />);
    await screen.findByText('Needs API key');
    expect(screen.queryByText(/2 connected/i)).toBeNull();
    expect(screen.getByText('2 total')).toBeTruthy();
    expect(screen.getByText('Anthropic')).toBeTruthy();
    expect(screen.getByRole('group', { name: 'Primary provider' })).toBeTruthy();
  });

  it('uses readable status text before, during and after a connection test', async () => {
    api.getProviders.mockResolvedValue({
      providers: [{ name: 'Work', kind: 'anthropic', configured: false }],
    });
    api.getRouting.mockResolvedValue({ default_model: '', capabilities: [] });
    api.listAllModels.mockResolvedValue({});
    api.testConnection
      .mockResolvedValueOnce({ ok: true, detail: '' })
      .mockResolvedValueOnce({ ok: false, detail: 'Provider offline' });

    render(<ProviderSettings />);
    expect((await screen.findByText('Needs API key')).style.color).toBe('var(--hachi-working-fg)');
    const test = screen.getByRole('button', { name: 'Test' });
    fireEvent.click(test);
    expect(screen.getByText('Testing…').style.color).toBe('var(--hachi-working-fg)');
    expect((await screen.findByText('Connected')).style.color).toBe('var(--hachi-success-fg)');

    fireEvent.click(test);
    expect((await screen.findByText('Connection failed')).style.color).toBe(
      'var(--hachi-danger-fg)',
    );
    expect(screen.getByRole('status').textContent).toBe('Connection failed');
    expect(screen.getByText('Provider offline')).toBeTruthy();
  });
});

describe('ProviderSettings routing default model', () => {
  it('names a routing override by the task it applies to (BB-289)', async () => {
    api.getProviders.mockResolvedValue({ providers: [] });
    api.getRouting.mockResolvedValue({
      default_model: '',
      capabilities: [{ name: 'coding', label: 'Code', models: [] }],
    });
    api.listAllModels.mockResolvedValue({});

    render(<ProviderSettings />);
    expect(await screen.findByRole('combobox', { name: 'Code' })).toBeTruthy();
  });

  it('updates inherited capability rows when the default model changes', async () => {
    api.getProviders.mockResolvedValue({ providers: [] });
    api.getRouting.mockResolvedValue({
      default_model: 'gpt-4o-mini',
      capabilities: [
        { name: 'reasoning', label: 'Chat / reasoning', models: ['gpt-4o-mini'] },
        { name: 'coding', label: 'Code', models: ['gpt-4o-mini'] },
      ],
    });
    api.listAllModels.mockResolvedValue({ __primary__: ['gpt-4o-mini', 'gpt-4o'] });
    api.setRouting.mockResolvedValue({
      default_model: 'gpt-4o',
      capabilities: [
        { name: 'reasoning', label: 'Chat / reasoning', models: ['gpt-4o'] },
        { name: 'coding', label: 'Code', models: ['gpt-4o'] },
      ],
    });

    render(<ProviderSettings />);
    const defaultSelect = await screen.findByLabelText(/Default model/i);
    fireEvent.change(defaultSelect, { target: { value: 'gpt-4o' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save routing' }));

    await waitFor(() => expect(api.setRouting).toHaveBeenCalledTimes(1));
    expect(api.setRouting).toHaveBeenCalledWith('gpt-4o', {
      reasoning: ['gpt-4o'],
      coding: ['gpt-4o'],
    });
  });
});

describe('ProviderSettings load error (BB-274)', () => {
  it('says plainly that the engine is unreachable, and loads again on Retry', async () => {
    api.getProviders.mockRejectedValueOnce(new ApiError('API GET /config/providers → 502', 502));
    api.getProviders.mockResolvedValue({ providers: [] });
    api.getRouting.mockResolvedValue({ default_model: 'gpt-4o', capabilities: [] });
    api.listAllModels.mockResolvedValue({});

    render(<ProviderSettings />);

    expect(
      await screen.findByText(
        "Hachi can't reach its engine. Check that it is running, then retry.",
      ),
    ).toBeTruthy();
    expect(screen.queryByText(/API GET/)).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('button', { name: 'Add provider' })).toBeTruthy();
  });

  it.each([
    [500, 'config_error'],
    [503, 'service_unavailable'],
  ])('keeps the message the gateway sent with a %i', async (status, code) => {
    api.getProviders.mockRejectedValue(
      new ApiError('The provider config file is not readable.', status, code),
    );
    api.getRouting.mockResolvedValue({ default_model: 'gpt-4o', capabilities: [] });
    api.listAllModels.mockResolvedValue({});

    render(<ProviderSettings />);

    expect(await screen.findByText('The provider config file is not readable.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
  });
});

describe('ProviderSettings routing that changed since the page loaded (BB-628)', () => {
  const routing = (defaultModel: string, reasoning: string, coding: string) => ({
    default_model: defaultModel,
    capabilities: [
      { name: 'reasoning', label: 'Chat / reasoning', models: [reasoning] },
      { name: 'coding', label: 'Code', models: [coding] },
    ],
  });

  async function saveCoding(model: string) {
    fireEvent.change(await screen.findByLabelText('Code'), { target: { value: model } });
    fireEvent.click(screen.getByRole('button', { name: 'Save routing' }));
    await screen.findByText('Routing saved');
  }

  it('does not put back the model that was replaced somewhere else', async () => {
    api.getProviders.mockResolvedValue({ providers: [] });
    api.listAllModels.mockResolvedValue({ __primary__: ['old', 'new', 'cheap'] });
    api.getRouting.mockResolvedValueOnce(routing('old', 'old', 'old'));
    api.getRouting.mockResolvedValue(routing('new', 'new', 'new'));
    api.setRouting.mockResolvedValue(routing('new', 'new', 'cheap'));

    render(<ProviderSettings />);
    await saveCoding('cheap');

    expect(api.setRouting).toHaveBeenCalledWith('new', { reasoning: ['new'], coding: ['cheap'] });
    expect(screen.getByLabelText('Default model')).toHaveProperty('value', 'new');
    expect(screen.getByLabelText('Chat / reasoning')).toHaveProperty('value', 'new');
  });

  it('does not bring back the model of a provider that was removed on the page', async () => {
    api.getProviders.mockResolvedValueOnce({
      providers: [{ name: 'second', kind: 'openai-compatible', model: 'big', configured: true }],
    });
    api.getProviders.mockResolvedValue({ providers: [] });
    api.listAllModels.mockResolvedValue({ __primary__: ['own', 'cheap'] });
    api.getRouting.mockResolvedValueOnce(routing('own', 'big', 'own'));
    api.getRouting.mockResolvedValue(routing('own', 'own', 'own'));
    api.setRouting.mockResolvedValue(routing('own', 'own', 'cheap'));
    api.removeProvider.mockResolvedValue({ ok: true });

    render(<ProviderSettings />);
    fireEvent.click(await screen.findByRole('button', { name: 'Remove second' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm remove second' }));

    await waitFor(() =>
      expect(screen.getByLabelText('Chat / reasoning')).toHaveProperty('value', 'own'),
    );
    await saveCoding('cheap');
    expect(api.setRouting).toHaveBeenCalledWith('own', { reasoning: ['own'], coding: ['cheap'] });
  });
});

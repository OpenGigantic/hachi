import { beforeEach, describe, expect, it, vi } from 'vitest';

const { apiGet, apiSend } = vi.hoisted(() => ({ apiGet: vi.fn(), apiSend: vi.fn() }));

vi.mock('../../lib/data/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/data/client')>();
  return { ...actual, USE_MOCKS: false, apiGet, apiSend };
});

import { connectIntegration, disconnectIntegration } from './data';
import { useIntegrationsStore } from './store';

const connectStatus = () => useIntegrationsStore.getState().connectStatus.tavily;
const disconnectStatus = () => useIntegrationsStore.getState().disconnectStatus.tavily;

beforeEach(() => {
  useIntegrationsStore.setState({ connectStatus: {}, disconnectStatus: {} });
  apiGet.mockReset().mockResolvedValue([]);
  apiSend.mockReset().mockResolvedValue({});
});

describe('connectIntegration request status', () => {
  it('is loading until the gateway answers, and refuses a second request', async () => {
    const first = connectIntegration('tavily');

    expect(connectStatus()).toBe('loading');
    await expect(connectIntegration('tavily')).resolves.toBe(false);
    await expect(first).resolves.toBe(true);
    expect(connectStatus()).toBe('idle');
    expect(apiSend).toHaveBeenCalledTimes(1);
  });

  it('records a failure when the gateway refuses', async () => {
    apiSend.mockRejectedValue(new Error('refused'));

    await expect(connectIntegration('tavily')).resolves.toBe(false);

    expect(connectStatus()).toBe('error');
  });
});

describe('disconnectIntegration request status', () => {
  it('is loading until the gateway answers, then idle', async () => {
    const request = disconnectIntegration('tavily');

    expect(disconnectStatus()).toBe('loading');
    await expect(request).resolves.toBe(true);
    expect(disconnectStatus()).toBe('idle');
  });

  it('records a failure when the gateway refuses', async () => {
    apiSend.mockRejectedValue(new Error('refused'));

    await expect(disconnectIntegration('tavily')).resolves.toBe(false);

    expect(disconnectStatus()).toBe('error');
  });
});

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useStore } from '../../lib/store/store';
import { SummonJarvisButton } from './components/SummonJarvisButton';
import { SummonJarvisModal } from './components/SummonJarvisModal';

vi.mock('../../lib/ui/platform', () => ({
  isMac: vi.fn(() => true),
}));

vi.mock('../../lib/data/client', () => ({
  API_BASE: '/api',
  USE_MOCKS: false,
  apiGet: vi.fn(),
  apiSend: vi.fn(),
  authHeaders: vi.fn(() => ({})),
  registerReconnectCallback: vi.fn(),
}));

vi.mock('../../lib/data/sse', () => ({
  streamSSE: vi.fn(),
}));

import { apiGet, apiSend } from '../../lib/data/client';
import { streamSSE } from '../../lib/data/sse';
import { isMac } from '../../lib/ui/platform';

const mockIsMac = vi.mocked(isMac);
const mockApiGet = vi.mocked(apiGet);
const mockApiSend = vi.mocked(apiSend);
const mockStreamSSE = vi.mocked(streamSSE);

describe('Jarvis macOS onboarding', () => {
  afterEach(() => {
    cleanup();
  });

  beforeEach(() => {
    vi.clearAllMocks();
    mockIsMac.mockReturnValue(true);
    useStore.setState({
      jarvisOpen: false,
      jarvisStatus: null,
      dataMode: 'live',
    });
  });

  it('hides the Summon Jarvis button on non-macOS browsers', () => {
    mockIsMac.mockReturnValue(false);
    render(<SummonJarvisButton />);
    expect(screen.queryByRole('button', { name: /summon jarvis/i })).toBeNull();
  });

  it('shows Summon Jarvis on macOS and opens the onboarding dialog', async () => {
    mockApiGet.mockResolvedValue({
      supported: true,
      platform: 'darwin',
      installed: false,
      binary_path: null,
      helper_installed: false,
      version: null,
      permissions: {
        platform: 'darwin',
        screen_recording: false,
        accessibility: false,
        input_monitoring: false,
        microphone_available: true,
        all_required_granted: false,
      },
      local_model: {
        model_id: 'mlx-community/Qwen3.5-9B-4bit',
        installed: false,
        cache_path: '',
        size_mb: 0,
      },
    });

    render(
      <>
        <SummonJarvisButton />
        <SummonJarvisModal />
      </>,
    );

    const trigger = await screen.findByRole('button', { name: /summon jarvis/i });
    fireEvent.click(trigger);

    expect(await screen.findByRole('dialog', { name: /summon jarvis for macos/i })).toBeTruthy();
    expect(screen.getByRole('button', { name: /install jarvis companion/i })).toBeTruthy();
  });

  it('walks through install, storyline, permissions, and Liquid Glass takeover preview', async () => {
    const uninstalled = {
      supported: true,
      platform: 'darwin',
      installed: false,
      binary_path: null,
      helper_installed: false,
      version: null,
      permissions: {
        platform: 'darwin',
        screen_recording: false,
        accessibility: false,
        input_monitoring: false,
        microphone_available: true,
        all_required_granted: false,
      },
      local_model: {
        model_id: 'mlx-community/Qwen3.5-9B-4bit',
        installed: false,
        cache_path: '',
        size_mb: 0,
      },
    };
    const installed = {
      ...uninstalled,
      installed: true,
      binary_path: '/Users/test/.local/bin/hachi-jarvis',
      helper_installed: true,
      version: '1.1.0',
    };

    mockApiGet.mockResolvedValueOnce(uninstalled).mockResolvedValue(installed);
    mockStreamSSE.mockImplementation(async (_path, handlers) => {
      handlers.onMessage({
        event: 'message',
        data: JSON.stringify({ event: 'progress', percent: 55, message: 'Installing companion.' }),
      });
      handlers.onMessage({
        event: 'message',
        data: JSON.stringify({ event: 'complete', percent: 100, message: 'Installed.' }),
      });
    });
    mockApiSend.mockResolvedValue({ ok: true, duration_s: 4.0, detail: '' });

    useStore.setState({ jarvisOpen: true, jarvisStatus: uninstalled });
    render(<SummonJarvisModal />);

    fireEvent.click(await screen.findByRole('button', { name: /install jarvis companion/i }));

    expect(
      await screen.findByText(/hachi befriended jarvis so your mac gets native vision and hands/i),
    ).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /skip, use cloud and local ocr/i }));
    expect(await screen.findByText('Screen Recording')).toBeTruthy();
    expect(screen.getByText('Accessibility')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /^continue$/i }));
    const previewBtn = await screen.findByRole('button', {
      name: /preview liquid glass takeover/i,
    });
    fireEvent.click(previewBtn);

    await waitFor(() => {
      expect(mockApiSend).toHaveBeenCalledWith('POST', '/jarvis/preview-hud', { seconds: 4 });
    });
  });
});

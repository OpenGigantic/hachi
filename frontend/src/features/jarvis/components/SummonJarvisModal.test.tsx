import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useStore } from '../../../lib/store/store';
import type { JarvisPermissions, JarvisStatus } from '../store';
import { SummonJarvisModal } from './SummonJarvisModal';

vi.mock('../../../lib/data/client', () => ({
  API_BASE: '/api',
  USE_MOCKS: false,
  apiGet: vi.fn(),
  apiSend: vi.fn(),
  authHeaders: vi.fn(() => ({})),
  registerReconnectCallback: vi.fn(),
}));

vi.mock('../../../lib/data/sse', () => ({ streamSSE: vi.fn() }));

import { apiGet, apiSend } from '../../../lib/data/client';
import { streamSSE } from '../../../lib/data/sse';

const RAW_ERROR = '<urlopen error [Errno 8] nodename nor servname provided, or not known>';

function permissions(granted: Partial<JarvisPermissions> = {}): JarvisPermissions {
  const each = { screen_recording: false, accessibility: false, input_monitoring: false };
  const merged = { ...each, ...granted };
  return {
    platform: 'darwin',
    microphone_available: true,
    all_required_granted:
      merged.screen_recording && merged.accessibility && merged.input_monitoring,
    ...merged,
  };
}

const ALL = permissions({ screen_recording: true, accessibility: true, input_monitoring: true });

function installed(granted: JarvisPermissions, hasModel = false): JarvisStatus {
  return {
    supported: true,
    platform: 'darwin',
    installed: true,
    helper_installed: true,
    version: '1.47.2',
    permissions: granted,
    local_model: {
      model_id: 'mlx-community/Qwen3.5-9B-4bit',
      installed: hasModel,
      cache_path: '',
      size_mb: hasModel ? 5982.4 : 0,
    },
  };
}

const NOT_INSTALLED: JarvisStatus = {
  ...installed(permissions()),
  installed: false,
  helper_installed: false,
  version: null,
};

/** Opens the dialog with a stored status, which the gateway then confirms. */
function openWith(status: JarvisStatus) {
  vi.mocked(apiGet).mockResolvedValue(status);
  useStore.setState({ jarvisOpen: true, jarvisStatus: status });
  render(<SummonJarvisModal />);
}

/** Lets a test send the events of the next stream, and end it, one at a time. */
function controlStream() {
  let send: (event: object) => void = () => {};
  let end: () => void = () => {};
  let signal: AbortSignal | undefined;
  vi.mocked(streamSSE).mockImplementation((_path, handlers, options) => {
    signal = options?.signal;
    send = (event) => handlers.onMessage({ event: 'message', data: JSON.stringify(event) });
    return new Promise((resolve) => {
      end = resolve;
      signal?.addEventListener('abort', () => resolve());
    });
  });
  return {
    send: (event: object) => act(() => send(event)),
    end: () => act(async () => end()),
    isAborted: () => signal?.aborted,
  };
}

const button = (name: string | RegExp) => screen.getByRole('button', { name });
const click = (name: string | RegExp) => fireEvent.click(button(name));
const currentStep = () =>
  within(screen.getByRole('list', { name: 'Jarvis setup steps' }))
    .getAllByRole('button')
    .find((step) => step.getAttribute('aria-current') === 'step')?.textContent;

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('Jarvis setup: the first step', () => {
  it('follows the stored status while the gateway has not answered yet (BB-1495)', () => {
    vi.mocked(apiGet).mockReturnValue(new Promise(() => {}));
    useStore.setState({ jarvisOpen: true, jarvisStatus: installed(ALL, true) });
    render(<SummonJarvisModal />);

    expect(currentStep()).toBe('Ready');
  });

  it('says that it is checking when there is no stored status', async () => {
    let answer: (status: JarvisStatus) => void = () => {};
    vi.mocked(apiGet).mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    useStore.setState({ jarvisOpen: true, jarvisStatus: null });
    render(<SummonJarvisModal />);
    expect(screen.getByText('Checking Jarvis on this Mac.')).toBeTruthy();

    await act(async () => answer(NOT_INSTALLED));

    expect(button('Install Jarvis companion')).toBeTruthy();
  });

  it('offers another try when the gateway does not answer', async () => {
    vi.mocked(apiGet).mockRejectedValueOnce(new Error('offline'));
    useStore.setState({ jarvisOpen: true, jarvisStatus: null });
    render(<SummonJarvisModal />);
    expect((await screen.findByRole('alert')).textContent).toBe(
      "Hachi can't check Jarvis, because the gateway doesn't answer.",
    );

    vi.mocked(apiGet).mockResolvedValue(installed(permissions()));
    click('Try again');

    await waitFor(() => expect(currentStep()).toBe('Permissions'));
  });

  it('keeps the later steps closed until Jarvis is installed', () => {
    openWith(NOT_INSTALLED);

    for (const name of ['Models', 'Permissions', 'Ready']) {
      expect(button(name)).toHaveProperty('disabled', true);
    }
  });
});

describe('Jarvis setup: installing', () => {
  it('keeps the focus on the main button and shows a failure once, with its details closed', async () => {
    const stream = controlStream();
    openWith(NOT_INSTALLED);
    const main = button('Install Jarvis companion');
    main.focus();
    click('Install Jarvis companion');
    stream.send({ event: 'progress', percent: 41, message: 'Downloaded 10.3 MB of 24.7 MB.' });

    expect(button('Installing')).toBe(main);
    expect(main.getAttribute('aria-busy')).toBe('true');
    const bar = screen.getByRole('progressbar', { name: 'Install progress' });
    expect(bar.getAttribute('aria-valuenow')).toBe('41');

    stream.send({ event: 'error', percent: 0, message: RAW_ERROR });
    await stream.end();

    expect(screen.getByRole('alert').textContent).toBe(
      "Hachi couldn't install Jarvis. Check your connection, then try again.",
    );
    expect(screen.getByText(/^Install the signed macOS Hachi Desktop Helper/)).toBeTruthy();
    expect(screen.queryByText(RAW_ERROR)).toBeNull();
    expect(document.activeElement).toBe(button('Try again'));

    click('Details');
    expect(screen.getAllByText(RAW_ERROR)).toHaveLength(1);
  });

  it('moves the focus to the main button when Stop goes away', () => {
    const stream = controlStream();
    openWith(NOT_INSTALLED);
    click('Install Jarvis companion');
    button('Stop').focus();

    click('Stop');

    expect(stream.isAborted()).toBe(true);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(document.activeElement).toBe(button('Install Jarvis companion'));
  });

  it('moves on to Models when it finishes', async () => {
    const stream = controlStream();
    openWith(NOT_INSTALLED);
    click('Install Jarvis companion');
    vi.mocked(apiGet).mockResolvedValue(installed(permissions()));

    stream.send({ event: 'complete', percent: 100 });
    await stream.end();

    await waitFor(() => expect(currentStep()).toBe('Models'));
  });

  it('leaves you on the step you went to meanwhile (BB-1495)', async () => {
    const stream = controlStream();
    openWith(installed(ALL, true));
    click('Install');
    click('Reinstall');
    click('Permissions');

    stream.send({ event: 'complete', percent: 100 });
    await stream.end();

    expect(currentStep()).toBe('Permissions');
  });
});

describe('Jarvis setup: the model download', () => {
  const PROGRESS = {
    event: 'progress',
    percent: 37,
    file: 'snapshots/main/model-00001-of-00002.safetensors',
    downloaded_mb: 2213.4,
    total_mb: 5982.4,
  };

  it('keeps going when you close the dialog, and shows it when you come back (BB-1494)', async () => {
    const stream = controlStream();
    openWith(installed(ALL));
    click('Download local vision model');
    stream.send(PROGRESS);

    click('Close');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(stream.isAborted()).toBe(false);

    act(() => useStore.getState().setJarvisOpen(true));
    expect(currentStep()).toBe('Models');
    expect(screen.getByTitle(PROGRESS.file).textContent).toBe('model-00001-of-00002.safetensors');
    expect(screen.getByText('2.2 GB of 5.8 GB')).toBeTruthy();

    vi.mocked(apiGet).mockResolvedValue(installed(ALL, true));
    stream.send({ event: 'complete', percent: 100 });
    await stream.end();
    await screen.findByText('mlx-community/Qwen3.5-9B-4bit is ready on this Mac (5.8 GB).');
  });

  it('offers no reinstall while the helper is downloading', () => {
    controlStream();
    openWith(installed(ALL));
    click('Download local vision model');

    click('Install');

    expect(button('Continue')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Reinstall' })).toBeNull();
  });

  it('stops when you say so, and keeps the focus in the dialog', async () => {
    const stream = controlStream();
    openWith(installed(ALL));
    click('Download local vision model');
    button('Stop download').focus();

    click('Stop download');

    expect(stream.isAborted()).toBe(true);
    expect(screen.queryByRole('progressbar')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    await waitFor(() => expect(button('Download local vision model')).toBeTruthy());
    expect(screen.getByRole('dialog').contains(document.activeElement)).toBe(true);
  });

  it('says what stopped it, and offers another try', async () => {
    const stream = controlStream();
    openWith(installed(ALL));
    click('Download local vision model');

    stream.send({ event: 'error', error: RAW_ERROR });
    await stream.end();

    expect(screen.getByRole('alert').textContent).toBe(
      'The model download stopped. Files that finished are kept.',
    );
    expect(button('Try again')).toBeTruthy();
    expect(button('Skip, use cloud and local OCR')).toBeTruthy();
  });
});

describe('Jarvis setup: permissions', () => {
  const ONLY_INPUT_MISSING = permissions({ screen_recording: true, accessibility: true });

  it('names Input Monitoring when it is the one that is missing (BB-1491)', async () => {
    vi.mocked(apiSend).mockResolvedValue(ONLY_INPUT_MISSING);
    openWith(installed(ONLY_INPUT_MISSING, true));
    expect(screen.queryByRole('button', { name: 'Open settings for Accessibility' })).toBeNull();

    click('Open settings for Input Monitoring');
    expect(apiSend).toHaveBeenCalledWith('POST', '/jarvis/permissions', {
      request_prompt: true,
      open_settings: 'input_monitoring',
    });
    await act(async () => {});

    click('Continue');
    expect(
      screen.getByText(
        "Jarvis is installed, but it can't act yet. It still needs Input Monitoring.",
      ),
    ).toBeTruthy();
    click('Back to permissions');
    expect(currentStep()).toBe('Permissions');
  });

  it('checks again only after the last check finished (BB-1495)', async () => {
    vi.useFakeTimers();
    openWith(installed(permissions(), true));
    await act(async () => {});
    vi.mocked(apiGet).mockClear();
    let answer: () => void = () => {};
    vi.mocked(apiGet).mockReturnValue(
      new Promise((resolve) => {
        answer = () => resolve(installed(ONLY_INPUT_MISSING, true));
      }),
    );

    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(apiGet).toHaveBeenCalledTimes(1);

    await act(async () => answer());
    await act(() => vi.advanceTimersByTimeAsync(2_400));
    expect(apiGet).toHaveBeenCalledTimes(1);
    await act(() => vi.advanceTimersByTimeAsync(200));
    expect(apiGet).toHaveBeenCalledTimes(2);
  });

  it('waits while the page is hidden, and checks when it is back (BB-1495)', async () => {
    vi.useFakeTimers();
    openWith(installed(permissions(), true));
    await act(async () => {});
    vi.mocked(apiGet).mockClear();

    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
    fireEvent(document, new Event('visibilitychange'));
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(apiGet).not.toHaveBeenCalled();

    hidden.mockReturnValue(false);
    fireEvent(document, new Event('visibilitychange'));
    await act(async () => {});
    expect(apiGet).toHaveBeenCalledTimes(1);
  });
});

describe('Jarvis setup: ready', () => {
  it('says how to use Jarvis, and closes', () => {
    openWith(installed(ALL, true));
    expect(screen.getByText(/^Jarvis is on watch\. Hold the Right Option key/)).toBeTruthy();

    click('Done');

    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('shows why the preview failed', async () => {
    vi.mocked(apiSend).mockResolvedValue({ ok: false, duration_s: 0, detail: RAW_ERROR });
    openWith(installed(ALL, true));

    click('Preview Liquid Glass takeover');

    expect((await screen.findByRole('alert')).textContent).toBe(
      "Jarvis couldn't play the preview.",
    );
    click('Details');
    expect(screen.getByText(RAW_ERROR)).toBeTruthy();
  });
});

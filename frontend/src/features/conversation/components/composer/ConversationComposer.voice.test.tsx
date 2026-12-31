// Voice modes of the composer: the "Talk to Hachi" menu, push-to-talk, and dictation.
// A fake browser SpeechRecognition stands in for the Web Speech API.

import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, type Mock, vi } from 'vitest';
import { useStore } from '../../../../lib/store/store';
import { ConversationComposer } from './ConversationComposer';

interface FakeResult {
  isFinal: boolean;
  0: { transcript: string };
}

class FakeRecognition {
  static last: FakeRecognition | null = null;
  lang = '';
  continuous = false;
  interimResults = false;
  onresult: ((event: { resultIndex: number; results: FakeResult[] }) => void) | null = null;
  onerror: ((event: { error: string }) => void) | null = null;
  onend: (() => void) | null = null;
  started = false;

  constructor() {
    FakeRecognition.last = this;
  }
  start() {
    this.started = true;
  }
  stop() {
    this.onend?.();
  }
  abort() {
    this.onend?.();
  }
  say(transcript: string, isFinal: boolean) {
    this.onresult?.({ resultIndex: 0, results: [{ isFinal, 0: { transcript } }] });
  }
}

const original = useStore.getState();
const win = window as unknown as { SpeechRecognition?: typeof FakeRecognition };
let startTask: Mock<(text: string) => void>;
let showToast: Mock<(text: string, tone?: string) => void>;
let startContinuous: Mock<() => void>;

function renderComposer(gatewayReady = false) {
  render(
    <ConversationComposer
      onOpenSessionsPicker={() => {}}
      onStartContinuous={startContinuous}
      gatewayReady={gatewayReady}
    />,
  );
}

function openVoiceMenu() {
  fireEvent.click(screen.getByRole('button', { name: 'Talk to Hachi' }));
}

function pick(name: string) {
  openVoiceMenu();
  fireEvent.click(screen.getByRole('menuitem', { name: new RegExp(`^${name}`) }));
}

beforeEach(() => {
  startTask = vi.fn<(text: string) => void>();
  showToast = vi.fn<(text: string, tone?: string) => void>();
  startContinuous = vi.fn<() => void>();
  FakeRecognition.last = null;
  win.SpeechRecognition = FakeRecognition;
  useStore.setState({ startTask, showToast, streaming: false, pendingAttachments: [] });
  useStore.getState().setComposer('');
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  delete win.SpeechRecognition;
  useStore.setState({ startTask: original.startTask, showToast: original.showToast });
  useStore.getState().setComposer('');
});

describe('ConversationComposer: voice menu', () => {
  it('offers three ways to talk and closes on Escape', () => {
    renderComposer();
    openVoiceMenu();
    const menu = screen.getByRole('menu', { name: 'Talk to Hachi' });
    expect(menu.textContent).toContain('Push to talk');
    expect(menu.textContent).toContain('Dictate');
    expect(
      screen.getByRole('menuitem', { name: /^Dictate\s*Speak and Hachi types it into the box\.$/ }),
    ).toBeTruthy();
    expect(menu.textContent).toContain('Continuous');
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('menu', { name: 'Talk to Hachi' })).toBeNull();
  });

  it('closes when you click outside it', () => {
    renderComposer();
    openVoiceMenu();
    fireEvent.mouseDown(document.body);
    expect(screen.queryByRole('menu', { name: 'Talk to Hachi' })).toBeNull();
  });

  it('starts continuous voice through the screen', () => {
    renderComposer();
    pick('Continuous');
    expect(startContinuous).toHaveBeenCalledOnce();
    expect(screen.queryByRole('menu', { name: 'Talk to Hachi' })).toBeNull();
  });
});

describe('ConversationComposer: push to talk', () => {
  it('swaps the text box for a hold button, and back', () => {
    renderComposer();
    pick('Push to talk');
    expect(screen.queryByRole('textbox', { name: 'Message Hachi' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Hold to talk' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Leave voice' }));
    expect(screen.getByRole('textbox', { name: 'Message Hachi' })).toBeTruthy();
  });

  it('sends what you said when you release', () => {
    renderComposer();
    pick('Push to talk');
    fireEvent.mouseDown(screen.getByRole('button', { name: 'Hold to talk' }));
    const rec = FakeRecognition.last;
    expect(rec?.started).toBe(true);
    expect(screen.getByRole('button', { name: 'Release to send' })).toBeTruthy();
    act(() => rec?.say('turn on the lights', true));
    fireEvent.mouseUp(screen.getByRole('button', { name: 'Release to send' }));
    expect(startTask).toHaveBeenCalledWith('turn on the lights');
    expect(screen.getByRole('textbox', { name: 'Message Hachi' })).toBeTruthy();
  });

  it('tells you when the browser has no speech recognition', () => {
    delete win.SpeechRecognition;
    renderComposer();
    pick('Push to talk');
    fireEvent.mouseDown(screen.getByRole('button', { name: 'Hold to talk' }));
    expect(showToast).toHaveBeenCalledWith(
      'Push-to-talk needs a Chromium browser or a configured voice provider',
      'blocked',
    );
  });
});

describe('ConversationComposer: dictation', () => {
  it('writes what you say after the draft, until you stop', () => {
    renderComposer();
    fireEvent.change(screen.getByRole('textbox', { name: 'Message Hachi' }), {
      target: { value: 'Note:' },
    });
    pick('Dictate');
    expect(screen.getByText('Dictating…')).toBeTruthy();
    act(() => FakeRecognition.last?.say('buy milk', false));
    expect(useStore.getState().composer).toBe('Note: buy milk');
    fireEvent.click(screen.getByRole('button', { name: 'Stop dictation' }));
    expect(screen.queryByText('Dictating…')).toBeNull();
    expect(useStore.getState().composer).toBe('Note: buy milk');
    expect(startTask).not.toHaveBeenCalled();
  });

  it('tells you when no engine can dictate', () => {
    delete win.SpeechRecognition;
    renderComposer();
    pick('Dictate');
    expect(showToast).toHaveBeenCalledWith(
      'Dictation needs a Chromium browser or a configured voice provider',
      'blocked',
    );
    expect(screen.queryByText('Dictating…')).toBeNull();
  });

  it('says the browser cannot record sound before asking the microphone', () => {
    delete win.SpeechRecognition;
    vi.stubGlobal('MediaRecorder', undefined);
    renderComposer(true);
    pick('Dictate');
    expect(showToast).toHaveBeenCalledWith("This browser can't record sound", 'blocked');
    expect(screen.queryByText('Dictating…')).toBeNull();

    pick('Push to talk');
    fireEvent.mouseDown(screen.getByRole('button', { name: 'Hold to talk' }));
    expect(screen.queryByRole('button', { name: 'Release to send' })).toBeNull();
    expect(showToast).toHaveBeenCalledWith("This browser can't record sound", 'blocked');
  });
});

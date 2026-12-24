import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import VoiceSettings from './VoiceSettings';

const voice = vi.hoisted(() => ({
  getVoiceConfig: vi.fn(),
  setVoiceConfig: vi.fn(),
  speakText: vi.fn(),
}));

vi.mock('../../../lib/data/domains/voice', () => voice);

beforeEach(() => {
  // jsdom has no object URLs and does not play audio.
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => undefined);
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
  voice.getVoiceConfig.mockResolvedValue({
    stt_provider: 'openai',
    tts_provider: 'openai',
    tts_voice: 'alloy',
    stt_model: null,
    tts_model: null,
    elevenlabs_voice_id: null,
    available: { tts_providers: ['openai', 'elevenlabs'], voices: ['alloy', 'echo'] },
    configured: true,
  });
  voice.speakText.mockResolvedValue('blob:sample');
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

describe('VoiceSettings voice sample (BB-285)', () => {
  it('speaks a sample in which Hachi names itself', async () => {
    render(<VoiceSettings />);

    fireEvent.click(await screen.findByRole('button', { name: 'Test voice' }));

    await waitFor(() => expect(voice.speakText).toHaveBeenCalledTimes(1));
    expect(voice.speakText).toHaveBeenCalledWith(
      'Hi, this is Hachi. This is how Hachi will sound.',
      { provider: 'openai', voice: 'alloy' },
    );
  });
});

describe('VoiceSettings addresses and keys (BB-623)', () => {
  const saved = {
    stt_provider: 'openai',
    stt_model: null,
    stt_base_url: 'https://listen.example/v1',
    stt_api_key_env: 'MY_STT',
    stt_server: 'https://listen.example/v1',
    tts_provider: 'openai',
    tts_model: 'own-voice',
    tts_base_url: 'https://speak.example/v1',
    tts_api_key_env: 'MY_TTS',
    tts_server: 'https://speak.example/v1',
    tts_voice: 'echo',
    elevenlabs_api_key_env: null,
    elevenlabs_voice_id: null,
    available: { tts_providers: ['openai', 'elevenlabs'], voices: ['alloy', 'echo'] },
    configured: true,
  };

  async function openAdvanced() {
    voice.getVoiceConfig.mockResolvedValue(saved);
    voice.setVoiceConfig.mockResolvedValue(saved);
    render(<VoiceSettings />);
    fireEvent.click(await screen.findByRole('button', { name: /^Advanced/ }));
  }

  function type(label: string, value: string) {
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
  }

  async function save() {
    fireEvent.click(screen.getByRole('button', { name: 'Save voice settings' }));
    await screen.findByText('Saved');
    return voice.setVoiceConfig.mock.calls[0][0];
  }

  it('shows the saved addresses and the names of their keys', async () => {
    await openAdvanced();

    expect(screen.getByLabelText('STT base URL')).toHaveProperty('value', saved.stt_base_url);
    expect(screen.getByLabelText('STT API key env var')).toHaveProperty('value', 'MY_STT');
    expect(screen.getByLabelText('TTS base URL')).toHaveProperty('value', saved.tts_base_url);
    expect(screen.getByLabelText('TTS API key env var')).toHaveProperty('value', 'MY_TTS');
    expect(screen.getByText(/Recordings go to https:\/\/listen\.example\/v1/)).toBeTruthy();
  });

  it('drops the key name of the old address and says so to the gateway', async () => {
    await openAdvanced();

    type('TTS base URL', 'https://other.example/v1');

    expect(screen.getByLabelText('TTS API key env var')).toHaveProperty('value', '');
    expect(await save()).toEqual({
      tts_base_url: 'https://other.example/v1',
      tts_api_key_env: null,
    });
  });

  it('brings the key name back with the saved address', async () => {
    await openAdvanced();

    type('TTS base URL', 'https://other.example/v1');
    type('TTS base URL', saved.tts_base_url);

    expect(screen.getByLabelText('TTS API key env var')).toHaveProperty('value', 'MY_TTS');
  });

  it('sends the key name that was typed for the new address, also when it is the same', async () => {
    await openAdvanced();

    type('STT base URL', 'https://other.example/v1');
    type('STT API key env var', 'MY_STT');

    expect(await save()).toEqual({
      stt_base_url: 'https://other.example/v1',
      stt_api_key_env: 'MY_STT',
    });
  });

  it('clears what the person emptied', async () => {
    await openAdvanced();

    type('TTS base URL', '');
    type('TTS model', '');

    expect(await save()).toEqual({ tts_base_url: null, tts_api_key_env: null, tts_model: null });
  });

  it('sends only what changed, so that variables in the environment keep working', async () => {
    await openAdvanced();

    fireEvent.click(screen.getByRole('button', { name: 'alloy' }));

    expect(await save()).toEqual({ tts_voice: 'alloy' });
  });

  it('does not call speech recognition on when nothing receives recordings', async () => {
    voice.getVoiceConfig.mockResolvedValue({ ...saved, stt_server: null });
    render(<VoiceSettings />);

    // An address can be saved here while its key is missing, so the text names both.
    expect(await screen.findByText(/needs a server and its key/)).toBeTruthy();
    expect(screen.queryByText('On')).toBeNull();
  });
});

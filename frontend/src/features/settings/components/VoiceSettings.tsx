// VoiceSettings: the "Voice" settings panel.
//
// Friendly front: a status hero with a one-click "Test voice", a provider toggle,
// and a voice picker you can audition (click a voice to hear it). The technical
// bits (API-key env-var names, models, custom base URLs) collapse under
// "Advanced". One "Save voice settings" button persists the whole form.
//
// Data: GET/PUT /voice/config, POST /voice/speak (preview/test). UI-only redesign.

import { useEffect, useRef, useState } from 'react';
import {
  getVoiceConfig,
  setVoiceConfig,
  speakText,
  type VoiceConfig,
} from '../../../lib/data/domains/voice';
import { Icon } from '../../../components/icons/Icon';
import { PageHeader } from '../../../components/ui/PageHeader';
import { Input } from '../../../components/ui/Input';
import { changeAddress, findVoiceChanges, toVoiceForm, type VoiceForm } from './voiceForm';
import styles from './VoiceSettings.module.css';
import panelStyles from './panel.module.css';

const OPENAI_VOICES = ['alloy', 'echo', 'fable', 'onyx', 'nova', 'shimmer'];
const SAMPLE_TEXT = 'Hi, this is Hachi. This is how Hachi will sound.';

export default function VoiceSettings() {
  const [config, setConfig] = useState<VoiceConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveOk, setSaveOk] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);

  const [form, setForm] = useState<VoiceForm>(() => toVoiceForm(null));
  const saved = toVoiceForm(config);

  function change(fields: Partial<VoiceForm>) {
    setForm((current) => ({ ...current, ...fields }));
  }

  // Preview/test playback
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const urlRef = useRef<string | null>(null);
  const [previewing, setPreviewing] = useState<string | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    getVoiceConfig()
      .then((cfg) => {
        if (cancelled) return;
        setConfig(cfg);
        setForm(toVoiceForm(cfg));
      })
      .catch(() => {
        /* gateway may be offline; show empty form */
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  function stopAudio() {
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current = null;
    }
    if (urlRef.current) {
      URL.revokeObjectURL(urlRef.current);
      urlRef.current = null;
    }
    setPreviewing(null);
  }

  // Cleanup on unmount.
  // biome-ignore lint/correctness/useExhaustiveDependencies: runs only on unmount; listing stopAudio would run the cleanup after every render
  useEffect(() => () => stopAudio(), []);

  async function play(key: string, voice: string) {
    setPreviewError(null);
    if (previewing === key) {
      stopAudio();
      return;
    }
    stopAudio();
    setPreviewing(key);
    try {
      const url = await speakText(SAMPLE_TEXT, { provider: form.tts_provider, voice });
      urlRef.current = url;
      const audio = new Audio(url);
      audioRef.current = audio;
      audio.onended = () => stopAudio();
      audio.onerror = () => {
        setPreviewError('Could not play the audio.');
        stopAudio();
      };
      await audio.play();
    } catch (e: unknown) {
      setPreviewError(
        e instanceof Error ? e.message : 'Could not play. Check your API key under Advanced.',
      );
      setPreviewing(null);
    }
  }

  async function handleSave() {
    setSaving(true);
    setSaveError(null);
    setSaveOk(false);
    try {
      const updated = await setVoiceConfig(findVoiceChanges(form, saved));
      setConfig(updated);
      setForm(toVoiceForm(updated));
      setSaveOk(true);
      setTimeout(() => setSaveOk(false), 2500);
    } catch (err: unknown) {
      setSaveError(err instanceof Error ? err.message : 'Could not save voice settings');
    } finally {
      setSaving(false);
    }
  }

  const configured = config?.configured ?? false;
  const ttsProviders = config?.available?.tts_providers ?? ['openai', 'elevenlabs'];
  const ttsProvider = form.tts_provider;
  const voices = config?.available?.voices ?? OPENAI_VOICES;
  const listeningAt = config?.stt_server ?? null;
  const speakingAt = config?.tts_server ?? null;
  const spokenVoice =
    saved.tts_provider === 'elevenlabs'
      ? saved.elevenlabs_voice_id || 'the default voice'
      : saved.tts_voice;
  const inUse = [
    listeningAt && `Recordings go to ${listeningAt}`,
    speakingAt && `Hachi speaks with ${spokenVoice} through ${speakingAt}`,
  ].filter(Boolean);

  if (loading) {
    return (
      <div>
        <PageHeader title="Voice" intro="Talk to Hachi, and let it talk back." />
        <div className={styles.loadingCard}>Loading voice config…</div>
      </div>
    );
  }

  return (
    <div>
      <PageHeader title="Voice" intro="Talk to Hachi, and let it talk back." />

      <div className={styles.sections}>
        {/* Status hero */}
        <div className={styles.statusCard}>
          <div
            className={[
              styles.statusIcon,
              configured ? styles.statusIconReady : styles.statusIconPending,
            ]
              .filter(Boolean)
              .join(' ')}
          >
            <Icon name="mic" size={22} />
          </div>
          <div className={styles.statusText}>
            <div className={styles.statusTitle}>
              {configured ? 'Voice is ready' : "Voice isn't set up yet"}
            </div>
            <div className={styles.statusDetail}>
              {configured ? inUse.join(' · ') : 'Add an API key under Advanced to enable speech.'}
            </div>
          </div>
          <button
            type="button"
            onClick={() =>
              void play(
                '__test__',
                ttsProvider === 'elevenlabs' ? form.elevenlabs_voice_id : form.tts_voice,
              )
            }
            className={styles.testButton}
          >
            <Icon name={previewing === '__test__' ? 'volume-2' : 'play'} size={14} />
            {previewing === '__test__' ? 'Playing…' : 'Test voice'}
          </button>
        </div>

        {/* Hachi's voice (TTS) */}
        <div className={panelStyles.card}>
          <h2 className={styles.cardHeading}>Hachi's voice</h2>

          <div className={styles.providerLabel}>Provider</div>
          <div className={styles.providerToggle}>
            {ttsProviders.map((p, i) => {
              const sel = ttsProvider === p;
              return (
                <button
                  key={p}
                  type="button"
                  onClick={() => {
                    change({ tts_provider: p });
                    stopAudio();
                  }}
                  className={[
                    styles.providerOption,
                    i > 0 ? styles.providerOptionDivided : styles.providerOptionFirst,
                    sel ? styles.providerOptionSelected : styles.providerOptionIdle,
                  ]
                    .filter(Boolean)
                    .join(' ')}
                  style={{ font: `${sel ? 500 : 400} 13px var(--font-body)` }}
                >
                  {p}
                </button>
              );
            })}
          </div>

          {ttsProvider === 'elevenlabs' ? (
            <div className={styles.elevenLabsFields}>
              <Input
                label="ElevenLabs voice ID"
                value={form.elevenlabs_voice_id}
                onChange={(elevenlabs_voice_id) => change({ elevenlabs_voice_id })}
                placeholder="21m00Tcm4TlvDq8ikWAM"
                helperText='Find voice IDs in your ElevenLabs dashboard. Default: "Rachel".'
              />
              <button
                type="button"
                onClick={() => void play('voice:el', form.elevenlabs_voice_id)}
                className={styles.previewButton}
              >
                <Icon name={previewing === 'voice:el' ? 'volume-2' : 'play'} size={13} />
                {previewing === 'voice:el' ? 'Playing…' : 'Preview voice'}
              </button>
            </div>
          ) : (
            <>
              <div className={styles.voiceLabel}>
                Voice <span className={styles.voiceHint}>(click one to hear it)</span>
              </div>
              <div className={styles.voicePicker}>
                {voices.map((v) => {
                  const sel = form.tts_voice === v;
                  const isPlaying = previewing === `voice:${v}`;
                  return (
                    <button
                      key={v}
                      type="button"
                      aria-pressed={sel}
                      onClick={() => {
                        change({ tts_voice: v });
                        void play(`voice:${v}`, v);
                      }}
                      className={[
                        styles.voiceOption,
                        sel ? styles.voiceOptionSelected : styles.voiceOptionIdle,
                      ]
                        .filter(Boolean)
                        .join(' ')}
                      style={{
                        borderRadius: 9,
                        border: `1px solid ${sel ? 'var(--hachi-trust)' : 'var(--hachi-line)'}`,
                        font: `${sel ? 500 : 400} 12.5px var(--font-body)`,
                      }}
                    >
                      <Icon
                        name={isPlaying ? 'volume-2' : 'play'}
                        size={13}
                        style={{ color: sel ? 'var(--hachi-trust)' : 'var(--hachi-muted)' }}
                      />
                      {v}
                    </button>
                  );
                })}
              </div>
            </>
          )}

          {previewError && <div className={styles.previewError}>{previewError}</div>}
        </div>

        {/* Understanding you (STT) */}
        <div className={panelStyles.card}>
          <h2 className={styles.sttHeading}>Understanding you</h2>
          <div className={styles.sttRow}>
            <span className={styles.sttIcon}>
              <Icon name="mic" size={18} />
            </span>
            <div className={styles.sttText}>
              {listeningAt
                ? 'Tap the mic in the conversation composer to talk instead of type.'
                : 'Speech recognition is off. It needs a server and its key, which you set under Advanced.'}
            </div>
            {listeningAt && <span className={styles.sttBadge}>On</span>}
          </div>
        </div>

        {/* Advanced */}
        <div className={panelStyles.card}>
          <button
            type="button"
            onClick={() => setAdvancedOpen((v) => !v)}
            aria-expanded={advancedOpen}
            className={styles.advancedToggle}
          >
            <span className={styles.advancedIcon}>
              <Icon name="settings" size={17} />
            </span>
            <div className={styles.advancedText}>
              <div className={styles.advancedTitle}>Advanced</div>
              <div className={styles.advancedSummary}>
                API key env vars, models, custom endpoints
              </div>
            </div>
            <Icon name={advancedOpen ? 'chevron-down' : 'chevron-right'} size={16} />
          </button>

          {advancedOpen && (
            <div className={styles.advancedFields}>
              <div className={styles.advancedNote}>
                Keys are referenced by the name of the environment variable that holds them; they
                are never stored in settings directly.
              </div>

              <div className={styles.sttGroupLabel}>Speech-to-text (Whisper)</div>
              <Input
                label="STT API key env var"
                value={form.stt_api_key_env}
                onChange={(stt_api_key_env) => change({ stt_api_key_env })}
                placeholder="OPENAI_API_KEY"
                helperText="Without one, Hachi uses HACHI_STT_API_KEY or your OpenAI-compatible chat provider."
              />
              <Input
                label="STT model"
                value={form.stt_model}
                onChange={(stt_model) => change({ stt_model })}
                placeholder="whisper-1"
              />
              <Input
                label="STT base URL"
                value={form.stt_base_url}
                onChange={(address) => setForm(changeAddress(form, saved, 'stt', address))}
                placeholder="https://api.openai.com/v1"
                helperText="For another server than OpenAI. A new address needs the name of its own key."
              />

              {ttsProvider === 'openai' ? (
                <>
                  <div className={styles.openaiGroupLabel}>Text-to-speech (OpenAI)</div>
                  <Input
                    label="TTS API key env var"
                    value={form.tts_api_key_env}
                    onChange={(tts_api_key_env) => change({ tts_api_key_env })}
                    placeholder="OPENAI_API_KEY"
                    helperText="Without one, Hachi uses HACHI_TTS_API_KEY or your OpenAI-compatible chat provider."
                  />
                  <Input
                    label="TTS model"
                    value={form.tts_model}
                    onChange={(tts_model) => change({ tts_model })}
                    placeholder="tts-1"
                  />
                  <Input
                    label="TTS base URL"
                    value={form.tts_base_url}
                    onChange={(address) => setForm(changeAddress(form, saved, 'tts', address))}
                    placeholder="https://api.openai.com/v1"
                    helperText="For another server than OpenAI. A new address needs the name of its own key."
                  />
                </>
              ) : (
                <>
                  <div className={styles.elevenLabsGroupLabel}>Text-to-speech (ElevenLabs)</div>
                  <Input
                    label="ElevenLabs API key env var"
                    value={form.elevenlabs_api_key_env}
                    onChange={(elevenlabs_api_key_env) => change({ elevenlabs_api_key_env })}
                    placeholder="ELEVENLABS_API_KEY"
                    helperText="Name of the env var holding your ElevenLabs API key."
                  />
                </>
              )}
            </div>
          )}
        </div>

        {/* Save */}
        <div className={styles.saveRow}>
          <button
            type="button"
            onClick={() => void handleSave()}
            disabled={saving}
            className={[styles.saveButton, saving ? styles.saveButtonBusy : styles.saveButtonReady]
              .filter(Boolean)
              .join(' ')}
          >
            {saving ? 'Saving…' : 'Save voice settings'}
          </button>
          {saveOk && <span className={styles.savedNotice}>Saved</span>}
          {saveError && <span className={styles.saveErrorText}>{saveError}</span>}
        </div>
      </div>
    </div>
  );
}

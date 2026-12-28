// The fields of the Voice settings page, and what a save sends for them.

import type { VoiceConfig, VoiceConfigPatch } from '../../../lib/data/domains/voice';

export interface VoiceForm {
  tts_provider: VoiceConfig['tts_provider'];
  tts_voice: string;
  tts_model: string;
  tts_base_url: string;
  tts_api_key_env: string;
  stt_model: string;
  stt_base_url: string;
  stt_api_key_env: string;
  elevenlabs_api_key_env: string;
  elevenlabs_voice_id: string;
}

const TEXT_FIELDS = [
  'tts_voice',
  'tts_model',
  'tts_base_url',
  'tts_api_key_env',
  'stt_model',
  'stt_base_url',
  'stt_api_key_env',
  'elevenlabs_api_key_env',
  'elevenlabs_voice_id',
] as const;

/** Fill the form from the saved settings, or with the defaults before they are loaded. */
export function toVoiceForm(config: VoiceConfig | null): VoiceForm {
  return {
    tts_provider: config?.tts_provider ?? 'openai',
    tts_voice: config?.tts_voice ?? 'alloy',
    tts_model: config?.tts_model ?? '',
    tts_base_url: config?.tts_base_url ?? '',
    tts_api_key_env: config?.tts_api_key_env ?? '',
    stt_model: config?.stt_model ?? '',
    stt_base_url: config?.stt_base_url ?? '',
    stt_api_key_env: config?.stt_api_key_env ?? '',
    elevenlabs_api_key_env: config?.elevenlabs_api_key_env ?? '',
    elevenlabs_voice_id: config?.elevenlabs_voice_id ?? '',
  };
}

/**
 * Type another speech address. The saved key belongs to the saved address (BB-623), so its
 * name leaves the form with the address and comes back with it.
 */
export function changeAddress(
  form: VoiceForm,
  saved: VoiceForm,
  direction: 'stt' | 'tts',
  address: string,
): VoiceForm {
  const url = `${direction}_base_url` as const;
  const key = `${direction}_api_key_env` as const;
  let keyName = form[key];
  if (address === saved[url]) keyName ||= saved[key];
  else if (form[url] === saved[url] && keyName === saved[key]) keyName = '';
  return { ...form, [url]: address, [key]: keyName };
}

/**
 * Return only what the person changed, so that a save doesn't pin what the environment
 * or a default decides. An empty field clears the setting.
 */
export function findVoiceChanges(form: VoiceForm, saved: VoiceForm): VoiceConfigPatch {
  const changes: VoiceConfigPatch = {};
  if (form.tts_provider !== saved.tts_provider) changes.tts_provider = form.tts_provider;
  for (const field of TEXT_FIELDS) {
    const value = form[field].trim();
    if (value !== saved[field]) changes[field] = value || null;
  }
  // An address goes with the name of its key, also when that name is the same as before.
  if ('stt_base_url' in changes) changes.stt_api_key_env = form.stt_api_key_env.trim() || null;
  if ('tts_base_url' in changes) changes.tts_api_key_env = form.tts_api_key_env.trim() || null;
  return changes;
}

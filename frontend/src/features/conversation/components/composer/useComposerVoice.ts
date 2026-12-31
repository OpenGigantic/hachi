// useComposerVoice: the composer's "Talk to Hachi" menu and its push-to-talk and
// dictation modes, on the browser's speech recognition or the gateway's.

import { type RefObject, useEffect, useRef, useState } from 'react';
import { useStore } from '../../../../lib/store/store';
import {
  browserSpeechSupported,
  canRecordSound,
  type RecognizerHandle,
  type RecordController,
  recordAndTranscribe,
  startRecognition,
} from '../../../../lib/voice/speech';

type ComposerVoiceMode = null | 'push' | 'dictate';
type StoreState = ReturnType<typeof useStore.getState>;

interface ComposerVoiceOptions {
  composer: string;
  setComposer: StoreState['setComposer'];
  startTask: StoreState['startTask'];
  showToast: StoreState['showToast'];
  gatewayReady: boolean;
  onStartContinuous: () => void;
}

export interface ComposerVoice {
  voiceMenuOpen: boolean;
  toggleVoiceMenu: () => void;
  voiceMenuRef: RefObject<HTMLDivElement>;
  voiceBtnRef: RefObject<HTMLButtonElement>;
  dictating: boolean;
  isPush: boolean;
  pushRecording: boolean;
  pickVoice: (mode: 'push' | 'dictate' | 'continuous') => void;
  stopDictate: () => void;
  holdStart: () => void;
  holdEnd: () => void;
  exitVoice: () => void;
}

export function useComposerVoice({
  composer,
  setComposer,
  startTask,
  showToast,
  gatewayReady,
  onStartContinuous,
}: ComposerVoiceOptions): ComposerVoice {
  const voiceMenuRef = useRef<HTMLDivElement>(null);
  const voiceBtnRef = useRef<HTMLButtonElement>(null);
  const [voiceMenuOpen, setVoiceMenuOpen] = useState(false);
  const [voiceMode, setVoiceMode] = useState<ComposerVoiceMode>(null);
  const [pushRecording, setPushRecording] = useState(false);
  const voiceModeRef = useRef<ComposerVoiceMode>(null);
  const dictateRef = useRef<RecognizerHandle | null>(null);
  const dictateBaseRef = useRef('');
  const dictateRecorderRef = useRef<RecordController | null>(null);
  const pushRecognizerRef = useRef<RecognizerHandle | null>(null);
  const pushRecorderRef = useRef<RecordController | null>(null);
  const hasBrowserSpeech = browserSpeechSupported();

  useEffect(() => {
    voiceModeRef.current = voiceMode;
  }, [voiceMode]);

  // Stop any in-flight recognition / recording when the composer unmounts.
  useEffect(() => {
    return () => {
      dictateRef.current?.abort();
      pushRecognizerRef.current?.abort();
      dictateRecorderRef.current?.cancel();
      pushRecorderRef.current?.cancel();
    };
  }, []);

  // ── Voice menu ────────────────────────────────────────────────
  // Close the "Talk to Hachi" menu on outside click / Escape.
  useEffect(() => {
    if (!voiceMenuOpen) return;
    function onDown(e: MouseEvent) {
      const target = e.target as Node;
      // Ignore clicks on the toggle button. Its own onClick handles closing;
      // otherwise mousedown-close + click-reopen would leave the menu stuck open.
      if (voiceBtnRef.current?.contains(target)) return;
      if (voiceMenuRef.current && !voiceMenuRef.current.contains(target)) {
        setVoiceMenuOpen(false);
      }
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') setVoiceMenuOpen(false);
    }
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [voiceMenuOpen]);

  function pickVoice(mode: 'push' | 'dictate' | 'continuous') {
    setVoiceMenuOpen(false);
    if (mode === 'continuous') {
      onStartContinuous();
      return;
    }
    if (mode === 'dictate') {
      startDictate();
      return;
    }
    // push-to-talk: reveal the hold row; recording starts on hold.
    setVoiceMode('push');
  }

  // ── Dictate: stream a live transcript into the composer ──
  function startDictate() {
    dictateBaseRef.current = composer.trim() ? `${composer.trim()} ` : '';
    if (hasBrowserSpeech) {
      const handle = startRecognition({
        continuous: true,
        onPartial: (text) => setComposer((dictateBaseRef.current + text).trimStart()),
        onEnd: () => {
          dictateRef.current = null;
          if (voiceModeRef.current === 'dictate') setVoiceMode(null);
        },
        onError: (err) => {
          if (err === 'not-allowed' || err === 'service-not-allowed') {
            showToast('Microphone access denied', 'blocked');
          }
        },
      });
      if (!handle) {
        showToast('Dictation is not available in this browser', 'blocked');
        return;
      }
      dictateRef.current = handle;
      setVoiceMode('dictate');
      return;
    }
    // Fallback: gateway record → transcribe (no live preview).
    if (gatewayReady) {
      if (!canRecordSound()) {
        showToast("This browser can't record sound", 'blocked');
        return;
      }
      setVoiceMode('dictate');
      recordAndTranscribe()
        .then((ctrl) => {
          dictateRecorderRef.current = ctrl;
          void ctrl.done.then((text) => {
            dictateRecorderRef.current = null;
            if (text) setComposer((dictateBaseRef.current + text).trimStart());
            if (voiceModeRef.current === 'dictate') setVoiceMode(null);
          });
        })
        .catch(() => {
          showToast('Microphone access denied', 'blocked');
          setVoiceMode(null);
        });
      return;
    }
    showToast('Dictation needs a Chromium browser or a configured voice provider', 'blocked');
  }

  function stopDictate() {
    if (dictateRef.current) {
      dictateRef.current.stop(); // onEnd resets voiceMode
      return;
    }
    if (dictateRecorderRef.current) {
      dictateRecorderRef.current.stop(); // done handler resets voiceMode
      return;
    }
    setVoiceMode(null);
  }

  // ── Push-to-talk: hold to record, release to transcribe + send ──
  function holdStart() {
    if (voiceModeRef.current !== 'push' || pushRecording) return;
    if (hasBrowserSpeech) {
      const handle = startRecognition({
        continuous: false,
        onFinal: (text) => {
          pushRecognizerRef.current = null;
          const t = text.trim();
          setPushRecording(false);
          setVoiceMode(null);
          if (t && !useStore.getState().streaming) startTask(t);
        },
        onError: (err) => {
          pushRecognizerRef.current = null;
          setPushRecording(false);
          if (err === 'not-allowed' || err === 'service-not-allowed') {
            showToast('Microphone access denied', 'blocked');
          }
        },
      });
      if (!handle) {
        showToast('Push-to-talk is not available in this browser', 'blocked');
        return;
      }
      pushRecognizerRef.current = handle;
      setPushRecording(true);
      return;
    }
    if (gatewayReady) {
      if (!canRecordSound()) {
        showToast("This browser can't record sound", 'blocked');
        return;
      }
      setPushRecording(true);
      recordAndTranscribe()
        .then((ctrl) => {
          pushRecorderRef.current = ctrl;
        })
        .catch(() => {
          setPushRecording(false);
          showToast('Microphone access denied', 'blocked');
        });
      return;
    }
    showToast('Push-to-talk needs a Chromium browser or a configured voice provider', 'blocked');
  }

  function holdEnd() {
    if (!pushRecording) return;
    if (pushRecognizerRef.current) {
      pushRecognizerRef.current.stop(); // onFinal sends + resets
      return;
    }
    if (pushRecorderRef.current) {
      const ctrl = pushRecorderRef.current;
      pushRecorderRef.current = null;
      setPushRecording(false);
      setVoiceMode(null);
      ctrl.stop();
      void ctrl.done.then((text) => {
        const t = text.trim();
        if (t && !useStore.getState().streaming) startTask(t);
      });
      return;
    }
    setPushRecording(false);
  }

  function exitVoice() {
    pushRecognizerRef.current?.abort();
    pushRecognizerRef.current = null;
    pushRecorderRef.current?.cancel();
    pushRecorderRef.current = null;
    setPushRecording(false);
    setVoiceMode(null);
  }

  return {
    voiceMenuOpen,
    toggleVoiceMenu: () => setVoiceMenuOpen((v) => !v),
    voiceMenuRef,
    voiceBtnRef,
    dictating: voiceMode === 'dictate',
    isPush: voiceMode === 'push',
    pushRecording,
    pickVoice,
    stopDictate,
    holdStart,
    holdEnd,
    exitVoice,
  };
}

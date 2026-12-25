// TtsButton: the read-aloud control under a completed Hachi message, backed
// by the browser's SpeechSynthesis API. It shows only an icon.

import { useState } from 'react';
import { Icon } from '../../../components/icons/Icon';
import styles from './TtsButton.module.css';

export function TtsButton({ text, className }: { text: string; className: string }) {
  const [speaking, setSpeaking] = useState(false);

  function handleSpeak() {
    if (!('speechSynthesis' in window)) return;
    if (speaking) {
      window.speechSynthesis.cancel();
      setSpeaking(false);
      return;
    }
    // Strip markdown for a cleaner read-aloud experience.
    const plain = text
      .replace(/```[\s\S]*?```/g, '')
      .replace(/`([^`]+)`/g, '$1')
      .replace(/[*_~#>]/g, '')
      .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
      .trim();
    const utterance = new SpeechSynthesisUtterance(plain);
    utterance.onend = () => setSpeaking(false);
    utterance.onerror = () => setSpeaking(false);
    window.speechSynthesis.speak(utterance);
    setSpeaking(true);
  }

  if (!('speechSynthesis' in window)) return null;

  return (
    <button
      type="button"
      className={[
        'hachi-ghost-icon-btn-bg',
        className,
        speaking ? styles.buttonSpeaking : styles.buttonIdle,
      ]
        .filter(Boolean)
        .join(' ')}
      onClick={handleSpeak}
      title={speaking ? 'Stop speaking' : 'Read aloud'}
      aria-label={speaking ? 'Stop speaking' : 'Read aloud'}
    >
      <Icon name={speaking ? 'stop' : 'volume-2'} size={16} />
    </button>
  );
}

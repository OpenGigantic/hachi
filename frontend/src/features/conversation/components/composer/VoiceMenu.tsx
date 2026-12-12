// VoiceMenu: the "Talk to Hachi" menu that picks a voice mode.

import type { RefObject } from 'react';
import { VoiceOption } from './VoiceOption';
import styles from './VoiceMenu.module.css';

interface VoiceMenuProps {
  menuRef: RefObject<HTMLDivElement>;
  onPick: (mode: 'push' | 'dictate' | 'continuous') => void;
}

export function VoiceMenu({ menuRef, onPick }: VoiceMenuProps) {
  return (
    <div ref={menuRef} role="menu" aria-label="Talk to Hachi" className={styles.menu}>
      <div className={styles.title}>Talk to Hachi</div>
      <VoiceOption
        icon="mic"
        name="Push to talk"
        desc="Hold the button, release to send."
        onPick={() => onPick('push')}
      />
      <VoiceOption
        icon="audio-lines"
        name="Dictate"
        desc="Speak and I'll type it into the box."
        onPick={() => onPick('dictate')}
      />
      <VoiceOption
        icon="headphones"
        name="Continuous"
        desc="Hands-free, back-and-forth conversation."
        onPick={() => onPick('continuous')}
      />
    </div>
  );
}

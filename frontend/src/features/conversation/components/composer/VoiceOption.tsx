// VoiceOption: a row in the "Talk to Hachi" menu.

import { Icon } from '../../../../components/icons/Icon';
import styles from './VoiceOption.module.css';

interface VoiceOptionProps {
  icon: string;
  name: string;
  desc: string;
  onPick: () => void;
}

export function VoiceOption({ icon, name, desc, onPick }: VoiceOptionProps) {
  return (
    <button
      type="button"
      role="menuitem"
      className={['hachi-voice-option', styles.option].filter(Boolean).join(' ')}
      onClick={onPick}
      style={{ background: 'transparent' }}
    >
      <span className={styles.icon}>
        <Icon name={icon} size={18} />
      </span>
      <span className={styles.text}>
        <span className={styles.name}>{name}</span>
        <span className={styles.description}>{desc}</span>
      </span>
    </button>
  );
}

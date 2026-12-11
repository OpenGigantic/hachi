// StarterButton: a suggested chat-starter pill shown on an empty conversation.

import { Icon } from '../../../components/icons/Icon';
import styles from './StarterButton.module.css';

interface StarterButtonProps {
  label: string;
  icon: string;
  onClick: () => void;
}

export function StarterButton({ label, icon, onClick }: StarterButtonProps) {
  return (
    <button
      type="button"
      className={['hachi-starter-pill', styles.pill].filter(Boolean).join(' ')}
      onClick={onClick}
      style={{ background: 'var(--hachi-surface)' }}
    >
      <span className={styles.icon}>
        <Icon name={icon} size={14} />
      </span>
      {label}
    </button>
  );
}

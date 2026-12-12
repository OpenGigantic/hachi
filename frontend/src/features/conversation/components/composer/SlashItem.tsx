import styles from './SlashItem.module.css';
// SlashItem: a row in the "/" slash-command autocomplete popup.

interface SlashItemProps {
  id?: string;
  cmd: string;
  desc: string;
  active: boolean;
  onPick: () => void;
}

export function SlashItem({ id, cmd, desc, active, onPick }: SlashItemProps) {
  return (
    <button
      id={id}
      type="button"
      role="option"
      aria-selected={active}
      className={['hachi-slash-item', styles.item].filter(Boolean).join(' ')}
      onClick={onPick}
      style={{ background: active ? 'var(--hachi-cream)' : 'transparent' }}
    >
      <span className={styles.command}>{cmd}</span>
      <span className={styles.description}>{desc}</span>
    </button>
  );
}

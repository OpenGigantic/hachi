// VoiceWave: animated bars for dictate + push-to-talk indicators.

import styles from './VoiceWave.module.css';

export function VoiceWave({
  height = 20,
  color = 'var(--hachi-brand)',
}: {
  height?: number;
  color?: string;
}) {
  const delays = [0, 0.16, 0.32, 0.1, 0.24];
  return (
    <div className={styles.wave} style={{ height }} aria-hidden="true">
      {delays.map((d) => (
        <span
          key={d}
          className={styles.bar}
          style={{ height, background: color, animationDelay: `${d}s` }}
        />
      ))}
    </div>
  );
}

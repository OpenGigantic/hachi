import styles from './panel.module.css';

/** Inline toast/banner used inside section panels (errors and confirmations). */
export function Banner({ message, type }: { message: string; type: 'success' | 'error' }) {
  return (
    <div
      className={[styles.banner, type === 'success' ? styles.bannerSuccess : styles.bannerError]
        .filter(Boolean)
        .join(' ')}
    >
      {message}
    </div>
  );
}

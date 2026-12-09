import { useState } from 'react';
import { Icon } from '../../../components/icons/Icon';
import styles from './LeashInfoBand.module.css';

/** localStorage key for dismissing the "What is the leash?" info band. */
const LEASH_INFO_KEY = 'hachi.leash-info-dismissed';

/** A dismissible "What is the leash?" band, shown until the user dismisses it once. */
export function LeashInfoBand() {
  const [visible, setVisible] = useState<boolean>(
    () => localStorage.getItem(LEASH_INFO_KEY) !== '1',
  );

  const dismiss = () => {
    try {
      localStorage.setItem(LEASH_INFO_KEY, '1');
    } catch {
      // Storage is unavailable (for example, a private browsing quota). Hide the band anyway.
    }
    setVisible(false);
  };

  if (!visible) return null;

  return (
    <div role="status" aria-label="What is the leash?" className={styles.band}>
      <span className={styles.icon}>
        <Icon name="shield" size={16} />
      </span>
      <div className={styles.text}>
        <div className={styles.title}>What is the leash?</div>
        <div className={styles.body}>
          The leash is how you stay in control. Before Hachi runs anything risky or irreversible, it
          pauses here and asks. You decide: allow once, always allow, or decline. Hachi never acts
          without your say-so on gated actions.
        </div>
      </div>
      <button
        type="button"
        aria-label="Dismiss: What is the leash?"
        onClick={dismiss}
        className={styles.dismiss}
      >
        ×
      </button>
    </div>
  );
}

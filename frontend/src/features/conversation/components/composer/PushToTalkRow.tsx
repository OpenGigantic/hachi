// PushToTalkRow: replaces the text box in push-to-talk mode. Hold the button to
// record, release to send; the x button leaves voice mode.

import { Icon } from '../../../../components/icons/Icon';
import { VoiceWave } from './VoiceWave';
import styles from './PushToTalkRow.module.css';

interface PushToTalkRowProps {
  recording: boolean;
  onHoldStart: () => void;
  onHoldEnd: () => void;
  onLeave: () => void;
}

export function PushToTalkRow({ recording, onHoldStart, onHoldEnd, onLeave }: PushToTalkRowProps) {
  return (
    <div className={styles.row}>
      <button
        type="button"
        className={['hachi-composer-attach-btn', styles.leaveButton].filter(Boolean).join(' ')}
        onClick={onLeave}
        title="Leave voice"
        aria-label="Leave voice"
        style={{ background: 'transparent', color: 'var(--hachi-muted)' }}
      >
        <Icon name="x" size={18} />
      </button>
      <button
        type="button"
        onMouseDown={onHoldStart}
        onMouseUp={onHoldEnd}
        onMouseLeave={onHoldEnd}
        onTouchStart={(e) => {
          e.preventDefault();
          onHoldStart();
        }}
        onTouchEnd={(e) => {
          e.preventDefault();
          onHoldEnd();
        }}
        aria-label={recording ? 'Release to send' : 'Hold to talk'}
        className={[
          styles.holdButton,
          recording ? styles.holdButtonRecording : styles.holdButtonIdle,
        ]
          .filter(Boolean)
          .join(' ')}
        style={{
          borderRadius: 11,
          border: `0.5px solid ${recording ? 'transparent' : 'var(--hachi-line)'}`,
        }}
      >
        {recording ? (
          <>
            <VoiceWave height={22} color="currentColor" />
            <span className={styles.releaseLabel}>Release to send</span>
          </>
        ) : (
          <>
            <Icon name="mic" size={18} />
            <span className={styles.holdLabel}>Hold to talk</span>
          </>
        )}
      </button>
    </div>
  );
}

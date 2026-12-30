import { Icon } from '../../../components/icons/Icon';
import styles from './IntegrationCardView.module.css';

export type CardNoticesProps = {
  isUnconfigured: boolean;
  needsCredentials: boolean;
  isRisky: boolean;
  hasConnectFailed: boolean;
  hasDisconnectFailed: boolean;
  isOAuth: boolean;
  isGithub: boolean;
};

/** The hints and errors between an account card's header and its buttons. */
export function CardNotices({
  isUnconfigured,
  needsCredentials,
  isRisky,
  hasConnectFailed,
  hasDisconnectFailed,
  isOAuth,
  isGithub,
}: CardNoticesProps) {
  return (
    <>
      {isUnconfigured && !isGithub && (
        <div
          className={styles.note}
          title="An admin must configure the OAuth client ID and secret for this connector before users can connect."
        >
          <Icon name="key" size={13} className={styles.noteIcon} />
          Admin needs to set OAuth client credentials before this can be connected.
        </div>
      )}
      {needsCredentials && (
        <div className={styles.note}>
          <Icon name="key" size={13} className={styles.noteIcon} />
          Click &ldquo;Configure&rdquo; to enter your credentials.
        </div>
      )}
      {isRisky && (
        <div className={styles.alert}>
          <Icon name="alert" size={14} />
          Broad filesystem + shell access. Review what it can reach.
        </div>
      )}
      {hasConnectFailed && (
        <div className={styles.alert} role="alert">
          <Icon name="alert" size={14} />
          {isOAuth
            ? 'OAuth flow failed. Check popup permissions and try again.'
            : 'Connection failed. Check your gateway and try again.'}
        </div>
      )}
      {hasDisconnectFailed && (
        <div className={styles.alert} role="alert">
          <Icon name="alert" size={14} />
          Disconnect failed. Check your gateway and try again.
        </div>
      )}
    </>
  );
}

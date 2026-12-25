// ============================================================
// GithubCardNotice: gh CLI guidance for the GitHub card.
// ============================================================

import { Icon } from '../../components/icons/Icon';
import type { Integration } from '../../lib/data/types';
import styles from './GithubCardNotice.module.css';
import { githubCardState } from './githubCard';

export interface GithubCardNoticeProps {
  integration: Integration;
  isUnconfigured: boolean;
}

export function GithubCardNotice({ integration, isUnconfigured }: GithubCardNoticeProps) {
  const gh = githubCardState(integration);
  if (gh.isGh) {
    return (
      <div className={styles.notice}>
        <Icon name="circle-check" size={13} className={styles.icon} />
        Using the gh CLI login on this machine.
      </div>
    );
  }
  if (!isUnconfigured || !gh.isGithub) return null;
  const message = gh.ghInstalled
    ? 'Run gh auth login in your terminal, then check again.'
    : 'Install the gh CLI and run gh auth login, or set OAuth client credentials.';
  return (
    <div className={styles.notice} title={message}>
      <Icon name="key" size={13} className={styles.icon} />
      {message}
    </div>
  );
}

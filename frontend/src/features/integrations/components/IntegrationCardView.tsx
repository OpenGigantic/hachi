import { ConnectorLogo } from '../../../components/icons/ConnectorLogo';
import { Icon } from '../../../components/icons/Icon';
import { ConfirmButton } from '../../../components/ui/ConfirmButton';
import type { Integration } from '../../../lib/data/types';
import type { IntegrationExtended } from '../adapters';
import { GithubCardNotice } from '../GithubCardNotice';
import { type GithubCardState, githubCardState } from '../githubCard';
import type { ActionStatus } from '../store';
import { CardNotices } from './CardNotices';
import styles from './IntegrationCardView.module.css';
import { StatusChip } from './StatusChip';

/** What the card knows about how its account signs in. */
function describeAuth(integration: Partial<IntegrationExtended>, gh: GithubCardState) {
  const authType = integration.auth_type ?? 'none';
  // Default true for a gateway that doesn't send the field.
  const isConfigured = integration.configured ?? true;
  const isOAuth = authType === 'oauth2';
  return {
    isOAuth,
    isConfigured,
    // An API key connector with declared fields is always configurable by the user.
    hasCredentialFields: authType === 'apikey' && (integration.credential_fields?.length ?? 0) > 0,
    // OAuth is unconfigured when the admin hasn't set the client credentials and no gh login exists.
    isUnconfigured: isOAuth && !isConfigured && !gh.ghAuthenticated,
  };
}

type Auth = ReturnType<typeof describeAuth>;

function primaryLabel(
  status: Integration['status'],
  auth: Auth,
  request: ActionStatus,
  gh: GithubCardState,
): string {
  if (auth.isUnconfigured) return gh.canCheckGh ? 'Check again' : 'Needs setup';
  if (gh.isGh) return 'Refresh';
  if (request === 'loading') return 'Connecting…';
  if (request === 'error') return 'Retry';
  if (auth.hasCredentialFields) {
    return status === 'connected' ? 'Update credentials' : 'Configure';
  }
  if (status === 'connected') return 'Re-authorize';
  if (status === 'degraded') return 'Fix access';
  return auth.isOAuth ? 'Connect with OAuth' : 'Connect';
}

function primaryClass(
  status: Integration['status'],
  auth: Auth,
  request: ActionStatus,
  gh: GithubCardState,
): string {
  const needsKey = auth.hasCredentialFields && status !== 'connected';
  let tone: string | undefined;
  if (auth.isUnconfigured && !gh.canCheckGh) tone = styles.muted;
  else if (request === 'error') tone = styles.failed;
  else if (status === 'none' || needsKey) tone = styles.invite;
  const border = request !== 'error' && needsKey ? styles.needsKey : undefined;
  return [styles.primary, tone, border, request === 'error' ? styles.failed : undefined]
    .filter(Boolean)
    .join(' ');
}

export type IntegrationCardViewProps = {
  integration: Integration;
  onConnect: () => void;
  onDisconnect: () => void;
  connectStatus: ActionStatus;
  disconnectStatus: ActionStatus;
};

export function IntegrationCardView({
  integration,
  onConnect,
  onDisconnect,
  connectStatus,
  disconnectStatus,
}: IntegrationCardViewProps) {
  const gh = githubCardState(integration);
  const auth = describeAuth(integration, gh);
  const { hasCredentialFields, isUnconfigured } = auth;
  const isConnected = integration.status === 'connected';
  const isConnecting = connectStatus === 'loading';
  const isDisconnecting = disconnectStatus === 'loading';
  const primaryDisabled = (isUnconfigured && !gh.canCheckGh) || isConnecting || isDisconnecting;

  return (
    <div className={styles.card}>
      <div className={styles.head}>
        <div className={styles.logo}>
          <ConnectorLogo id={integration.id} size={22} />
        </div>
        <div className={styles.titles}>
          <div className={styles.name}>
            {integration.name}
            {hasCredentialFields && isConnected && (
              <span
                role="img"
                title="Credentials configured"
                aria-label="Credentials configured"
                className={styles.configured}
              >
                <Icon name="circle-check" size={14} className={styles.configuredIcon} />
              </span>
            )}
          </div>
          <div className={styles.can}>{integration.can}</div>
        </div>
        <StatusChip status={integration.status} size="card" />
      </div>

      <CardNotices
        isUnconfigured={isUnconfigured}
        needsCredentials={hasCredentialFields && !isConnected && connectStatus !== 'error'}
        isRisky={integration.risky}
        hasConnectFailed={connectStatus === 'error'}
        hasDisconnectFailed={disconnectStatus === 'error'}
        isOAuth={auth.isOAuth}
        isGithub={gh.isGithub}
      />
      <GithubCardNotice integration={integration} isUnconfigured={isUnconfigured} />

      <div className={styles.actions}>
        <button
          type="button"
          className={primaryClass(integration.status, auth, connectStatus, gh)}
          onClick={primaryDisabled ? undefined : onConnect}
          disabled={primaryDisabled}
          aria-busy={isConnecting}
          title={isUnconfigured ? gh.primaryTitle : undefined}
        >
          {primaryLabel(integration.status, auth, connectStatus, gh)}
        </button>
        {((isConnected && !gh.isGh) || (hasCredentialFields && auth.isConfigured)) &&
          (isDisconnecting ? (
            <span className={styles.clearing}>Clearing…</span>
          ) : (
            <ConfirmButton
              label={
                disconnectStatus === 'error'
                  ? 'Retry'
                  : hasCredentialFields
                    ? 'Clear'
                    : 'Disconnect'
              }
              confirmLabel={hasCredentialFields ? 'Clear?' : 'Disconnect?'}
              onConfirm={onDisconnect}
              tone="danger"
              ariaLabel={hasCredentialFields ? 'Clear credentials' : 'Disconnect integration'}
              style={{ opacity: isConnecting ? 0.65 : 1 }}
            />
          ))}
      </div>
    </div>
  );
}

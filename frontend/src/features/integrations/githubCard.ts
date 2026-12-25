// ============================================================
// GitHub card state for the Integrations screen.
// ============================================================

import type { IntegrationExtended } from '../../lib/data/domains/integrations';
import type { Integration } from '../../lib/data/types';

export interface GithubCardState {
  /** True for the GitHub connector. */
  isGithub: boolean;
  /** True when the card is backed by the local gh CLI login. */
  isGh: boolean;
  /** True when the primary action should reload the integration list. */
  reloadOnly: boolean;
  /** True when the primary action re-checks the gh CLI login. */
  canCheckGh: boolean;
  /** True when the local gh CLI is installed. */
  ghInstalled: boolean;
  /** True when the local gh CLI is logged in. */
  ghAuthenticated: boolean;
  /** Tooltip for the primary button when the connector is unconfigured. */
  primaryTitle: string | undefined;
}

export function githubCardState(integration: Integration): GithubCardState {
  const ext = integration as Partial<IntegrationExtended>;
  const isGithub = integration.id === 'github';
  const ghInstalled = ext.gh_cli?.installed ?? false;
  const ghAuthenticated = ext.gh_cli?.authenticated ?? false;
  const configured = ext.configured ?? true;
  const isGh = isGithub && ext.source === 'gh';
  const isUnconfigured = ext.auth_type === 'oauth2' && !configured && !ghAuthenticated;
  const canCheckGh = isGithub && ghInstalled && !ghAuthenticated;
  let primaryTitle: string | undefined;
  if (isUnconfigured) {
    primaryTitle = isGithub
      ? ghInstalled
        ? 'Run gh auth login in your terminal, then check again.'
        : 'Install the gh CLI and run gh auth login, or set OAuth client credentials.'
      : 'An admin must configure OAuth client credentials first.';
  }
  return {
    isGithub,
    isGh,
    reloadOnly: isGh || (isUnconfigured && ghInstalled),
    canCheckGh,
    ghInstalled,
    ghAuthenticated,
    primaryTitle,
  };
}

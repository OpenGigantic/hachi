import { useState } from 'react';
import type { Integration } from '../../../lib/data/types';
import { useStore } from '../../../lib/store/store';
import type { IntegrationExtended } from '../adapters';
import { connectIntegration, disconnectIntegration, loadIntegrations } from '../data';
import { githubCardState } from '../githubCard';
import { useIntegrationsStore } from '../store';
import { CredentialDialog } from './CredentialDialog';
import { IntegrationCardView } from './IntegrationCardView';

export type IntegrationCardProps = {
  integration: Integration;
};

/** One account: its card, the requests behind its buttons, and its credential dialog. */
export function IntegrationCard({ integration }: IntegrationCardProps) {
  const [showCredDialog, setShowCredDialog] = useState(false);
  const connectStatus = useIntegrationsStore((s) => s.connectStatus[integration.id]);
  const disconnectStatus = useIntegrationsStore((s) => s.disconnectStatus[integration.id]);
  const extended: Partial<IntegrationExtended> = integration;
  const { id, name } = integration;
  const authType = extended.auth_type;
  const credentialFields = extended.credential_fields ?? [];

  async function handleConnect() {
    if (githubCardState(integration).reloadOnly) return loadIntegrations();
    const result = await connectIntegration(id, authType, credentialFields);
    // An API key connector with declared fields asks for them first.
    if (result === 'needs_credentials') setShowCredDialog(true);
  }

  async function handleDisconnect() {
    await disconnectIntegration(id, authType, credentialFields);
  }

  return (
    <>
      <IntegrationCardView
        integration={integration}
        onConnect={handleConnect}
        onDisconnect={handleDisconnect}
        connectStatus={connectStatus ?? 'idle'}
        disconnectStatus={disconnectStatus ?? 'idle'}
      />
      {showCredDialog && credentialFields.length > 0 && (
        <CredentialDialog
          connectorId={id}
          connectorName={name}
          fields={credentialFields}
          connectorSource={extended.source ?? null}
          onClose={() => setShowCredDialog(false)}
          onSaved={() => {
            setShowCredDialog(false);
            useStore.getState().showToast(`${name} credentials saved`, 'success');
          }}
        />
      )}
    </>
  );
}

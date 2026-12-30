import { create } from 'zustand';

/** Where a connect or disconnect request stands, which also blocks a second submission. */
export type ActionStatus = 'idle' | 'loading' | 'error';

type IntegrationsState = {
  connectStatus: Record<string, ActionStatus>;
  disconnectStatus: Record<string, ActionStatus>;
  setConnectStatus: (id: string, status: ActionStatus) => void;
  setDisconnectStatus: (id: string, status: ActionStatus) => void;
};

/** Request status by integration id. It stays when you leave the screen and come back. */
export const useIntegrationsStore = create<IntegrationsState>()((set) => ({
  connectStatus: {},
  disconnectStatus: {},
  setConnectStatus: (id, status) =>
    set((s) => ({ connectStatus: { ...s.connectStatus, [id]: status } })),
  setDisconnectStatus: (id, status) =>
    set((s) => ({ disconnectStatus: { ...s.disconnectStatus, [id]: status } })),
}));

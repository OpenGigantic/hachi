export interface ShellStatus {
  gatewayVersion: string | null;
}

export const initialShellStatus: ShellStatus = { gatewayVersion: null };

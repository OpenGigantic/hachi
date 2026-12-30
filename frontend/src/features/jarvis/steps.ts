import type { JarvisPermissions, JarvisSettingsPane, JarvisStatus } from './store';

export type JarvisStep = 'install' | 'models' | 'permissions' | 'ready';

export interface RequiredPermission {
  key: 'screen_recording' | 'accessibility' | 'input_monitoring';
  pane: JarvisSettingsPane;
  name: string;
  purpose: string;
}

/** What the helper needs before it can act, with the names that macOS uses. */
export const REQUIRED_PERMISSIONS: RequiredPermission[] = [
  {
    key: 'screen_recording',
    pane: 'screen',
    name: 'Screen Recording',
    purpose: 'Lets Jarvis inspect only the windows you approve.',
  },
  {
    key: 'accessibility',
    pane: 'accessibility',
    name: 'Accessibility',
    purpose: 'Lets Jarvis move the cursor and type while you hold the leash.',
  },
  {
    key: 'input_monitoring',
    pane: 'input_monitoring',
    name: 'Input Monitoring',
    purpose: 'Lets Jarvis notice the Right Option key.',
  },
];

/** Older helpers don't report every permission, so their own verdict counts first. */
export function isGranted(permissions: JarvisPermissions, permission: RequiredPermission): boolean {
  return permissions.all_required_granted || permissions[permission.key];
}

/** The step that still needs you, or Ready when none does. */
export function firstStep(status: JarvisStatus): JarvisStep {
  if (!status.installed) return 'install';
  if (!status.permissions.all_required_granted) return 'permissions';
  return status.local_model.installed ? 'ready' : 'models';
}

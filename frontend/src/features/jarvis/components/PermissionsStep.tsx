import { Button } from '../../../components/ui/Button';
import { StatusPill } from '../../../components/ui/StatusPill';
import { isGranted, REQUIRED_PERMISSIONS } from '../steps';
import type { JarvisPermissions, JarvisSettingsPane } from '../store';
import styles from './PermissionsStep.module.css';
import { StoryStage } from './StoryStage';

export interface PermissionsStepProps {
  permissions: JarvisPermissions;
  onOpenSettings: (pane: JarvisSettingsPane) => void;
}

interface PermissionRowProps {
  name: string;
  purpose: string;
  /** Left out for an optional permission, which gets no pill. */
  granted?: boolean;
  onOpenSettings: () => void;
}

function PermissionRow({ name, purpose, granted, onOpenSettings }: PermissionRowProps) {
  return (
    <li className={styles.row}>
      <div>
        <div className={styles.head}>
          {name}
          {granted !== undefined && (
            <StatusPill status={granted ? 'done' : 'working'}>
              {granted ? 'granted' : 'needed'}
            </StatusPill>
          )}
        </div>
        <div className={styles.purpose}>{purpose}</div>
      </div>
      {!granted && (
        <Button
          variant="secondary"
          size="sm"
          onClick={onOpenSettings}
          aria-label={`Open settings for ${name}`}
        >
          Open settings
        </Button>
      )}
    </li>
  );
}

export function PermissionsStep({ permissions, onOpenSettings }: PermissionsStepProps) {
  return (
    <>
      <StoryStage step="permissions" />
      <ul className={styles.rows}>
        {REQUIRED_PERMISSIONS.map((permission) => (
          <PermissionRow
            key={permission.key}
            name={permission.name}
            purpose={permission.purpose}
            granted={isGranted(permissions, permission)}
            onOpenSettings={() => onOpenSettings(permission.pane)}
          />
        ))}
        <PermissionRow
          name="Microphone"
          purpose="Optional, for spoken tasks."
          onOpenSettings={() => onOpenSettings('microphone')}
        />
      </ul>
    </>
  );
}

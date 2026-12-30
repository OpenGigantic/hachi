import { useState } from 'react';
import { Icon } from '../../../../components/icons/Icon';
import { ChoiceList } from '../../../../components/ui/ChoiceList';
import { PageHeader } from '../../../../components/ui/PageHeader';
import { Row } from '../../../../components/ui/Row';
import { RowGroup } from '../../../../components/ui/RowGroup';
import { Switch } from '../../../../components/ui/Switch';
import { USE_MOCKS } from '../../../../lib/data/client';
import {
  addCommandLive,
  addFolderLive,
  removeCommandLive,
  removeFolderLive,
  setAskRuleLive,
  setSafetyLive,
  toggleOpToolLive,
} from '../../../../lib/data/domains/config';
import type { GrantedAccess, SafetyLevel } from '../../../../lib/data/types';
import { useStore } from '../../../../lib/store/store';
import { SAFETY_LEVELS } from '../../../../lib/ui/safetyLevels';
import { AllowedList } from '../AllowedList';
import styles from './PermissionsSection.module.css';

const LEVELS = SAFETY_LEVELS.map((level) => ({
  value: level.k,
  name: level.name,
  description: level.desc,
}));

/** What a list can't show: that everything or nothing is allowed, or that it isn't loaded. */
function describeReach(granted: GrantedAccess | undefined, kind: 'folder' | 'command') {
  if (USE_MOCKS) return null;
  if (!granted) return 'Not loaded.';
  if (kind === 'command' && !granted.runs_commands) {
    return "Hachi can't run commands at this safety level.";
  }
  const isEverything = kind === 'folder' ? granted.all_folders : granted.all_commands;
  return isEverything ? `Every ${kind}, except the blocked ones.` : null;
}

function SafetyLevelChoice() {
  const configLoaded = useStore((s) => s.configLoaded);
  const savedLevel = useStore((s) => s.safety);
  const notice = useStore((s) => s.safetyNotice);
  // Your choice stays until the gateway has answered, whatever loads in the meantime.
  const [pendingLevel, setPendingLevel] = useState<SafetyLevel | null>(null);
  const level = pendingLevel ?? savedLevel;

  function chooseLevel(next: SafetyLevel) {
    setPendingLevel(next);
    void setSafetyLive(next).finally(() => setPendingLevel(null));
  }

  if (!configLoaded) return <p className={styles.quiet}>Loading…</p>;
  return (
    <div>
      <ChoiceList label="Safety level" options={LEVELS} value={level} onChange={chooseLevel} />
      {notice && (
        <div role="status" className={styles.notice}>
          <Icon name="alert" size={15} />
          {notice}
        </div>
      )}
      {level === 'open' && (
        <div className={styles.warning}>
          <Icon name="alert" size={15} />
          Open lets Hachi act without asking, except for what you turn on under "Ask before…".
          Reserve it for trusted, sandboxed work.
        </div>
      )}
      <p className={styles.quiet}>
        A new level also applies to open chats, after the reply that is running.
      </p>
    </div>
  );
}

function AskBeforeRules() {
  const rules = useStore((s) => s.askRules);
  return (
    <RowGroup
      title="Ask before…"
      note="At the Standard and Open levels, Hachi asks before it sends or deletes, and refuses when nobody can answer, such as in a schedule. Turning a rule off allows nothing that the level itself asks about. Hachi recognizes common commands and scripts, but it can't tell what another program does once it runs. Opening a web page doesn't count as sending. A task always stops at its spending cap, whether that rule is on or off."
    >
      {rules.length === 0 ? (
        <p className={styles.quiet}>No rules loaded.</p>
      ) : (
        rules.map((rule) => (
          <Row key={rule.id} label={rule.label}>
            <Switch
              checked={rule.on}
              onChange={() => void setAskRuleLive(rule.id, !rule.on)}
              ariaLabel={rule.label}
            />
          </Row>
        ))
      )}
    </RowGroup>
  );
}

/** When Hachi asks first, and what it may use without asking. */
export default function PermissionsSection() {
  const folders = useStore((s) => s.allowedFolders);
  const commands = useStore((s) => s.allowedCommands);
  const granted = useStore((s) => s.grantedAccess);
  const tools = useStore((s) => s.opTools);
  const operator = useStore((s) => s.operator);

  return (
    <>
      <PageHeader title="Permissions" intro="You hold the leash. Choose when Hachi asks first." />
      <SafetyLevelChoice />
      <div className={styles.groups}>
        <AskBeforeRules />
        <AllowedList
          title="Folders Hachi may use"
          items={folders}
          note={describeReach(granted, 'folder')}
          addLabel="Add a folder"
          placeholder="~/path/to/folder"
          onAdd={(path) => void addFolderLive(path)}
          onRemove={(path) => void removeFolderLive(path)}
        />
        <AllowedList
          title="Commands it may run"
          items={commands}
          note={describeReach(granted, 'command')}
          addLabel="Add a command"
          placeholder="command name"
          onAdd={(command) => void addCommandLive(command.trim())}
          onRemove={(command) => void removeCommandLive(command)}
        />
        {operator && (
          <RowGroup title="Tools">
            {tools.map((tool) => (
              <Row key={tool.id} label={tool.label} note={tool.scope}>
                <Switch
                  checked={tool.on}
                  onChange={() => void toggleOpToolLive(tool.id)}
                  ariaLabel={tool.label}
                />
              </Row>
            ))}
          </RowGroup>
        )}
      </div>
    </>
  );
}

// PermissionsSection: the leash (safety level), "Ask before…" rules, and the
// operator-only folders / commands / tools reach. Carried over from the previous
// single-scroll Settings page. Safety changes still persist live via the gateway;
// the flicker guard (pendingSafety) is preserved.

import { useState, useEffect, useRef } from 'react';
import { useStore } from '../../../../lib/store/store';
import { Icon } from '../../../../components/icons/Icon';
import { Switch } from '../../../../components/ui/Switch';
import { USE_MOCKS } from '../../../../lib/data/client';
import type { GrantedAccess, SafetyLevel } from '../../../../lib/data/types';
import { SAFETY_LEVELS } from '../../../../lib/ui/safetyLevels';
import {
  setSafetyLive,
  setAskRuleLive,
  addFolderLive,
  addCommandLive,
  removeFolderLive,
  removeCommandLive,
  toggleOpToolLive,
} from '../../../../lib/data/domains/config';
import { PanelHeader } from '../panel';
import styles from './PermissionsSection.module.css';
import panelStyles from '../panel.module.css';

interface InlineInputProps {
  placeholder: string;
  /** Gets the text as typed, because spaces can be part of a folder's name. */
  onConfirm: (value: string) => void;
  onCancel: () => void;
}

function InlineInput({ placeholder, onConfirm, onCancel }: InlineInputProps) {
  const [value, setValue] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  function handleKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    if (e.key === 'Enter') {
      e.preventDefault();
      if (value.trim()) onConfirm(value);
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      onCancel();
    }
  }

  return (
    <span className={styles.inlineInput}>
      <input
        ref={inputRef}
        type="text"
        value={value}
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={handleKeyDown}
        placeholder={placeholder}
        className={styles.inlineInputField}
      />
      <button
        type="button"
        onClick={() => {
          if (value.trim()) onConfirm(value);
        }}
        disabled={!value.trim()}
        className={[
          styles.addButton,
          value.trim() ? styles.addButtonEnabled : styles.addButtonDisabled,
        ]
          .filter(Boolean)
          .join(' ')}
      >
        Add
      </button>
      <button type="button" onClick={onCancel} className={styles.cancelButton}>
        Cancel
      </button>
    </span>
  );
}

function Chip({ value, onRemove }: { value: string; onRemove: (v: string) => void }) {
  return (
    <span className={styles.chip}>
      {value}
      <button
        type="button"
        className={['hachi-chip-remove-btn', styles.chipRemoveButton].filter(Boolean).join(' ')}
        onClick={() => onRemove(value)}
        style={{ color: 'var(--hachi-muted)' }}
        aria-label={`Remove ${value}`}
      >
        <Icon name="minus" size={13} />
      </button>
    </span>
  );
}

function AddChipButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} className={styles.addChipButton}>
      <Icon name="plus" size={13} />
      {label}
    </button>
  );
}

/** What a list can't show: that everything or nothing is allowed, or that it isn't loaded. */
function describeReach(granted: GrantedAccess | undefined, kind: 'folder' | 'command') {
  if (!granted) return 'Not loaded.';
  if (kind === 'command' && !granted.runs_commands) {
    return "Hachi can't run commands at this safety level.";
  }
  const isEverything = kind === 'folder' ? granted.all_folders : granted.all_commands;
  return isEverything ? `Every ${kind}, except the blocked ones.` : null;
}

export default function PermissionsSection() {
  const configLoaded = useStore((s) => s.configLoaded);
  const safety = useStore((s) => s.safety);
  const safetyNotice = useStore((s) => s.safetyNotice);
  const askRules = useStore((s) => s.askRules);
  const allowedFolders = useStore((s) => s.allowedFolders);
  const allowedCommands = useStore((s) => s.allowedCommands);
  const grantedAccess = useStore((s) => s.grantedAccess);
  const opTools = useStore((s) => s.opTools);
  const operator = useStore((s) => s.operator);
  // Use Live functions so removals are persisted to the gateway (T2 / BB-78).

  // Hold the user's chosen value until setSafetyLive's full round-trip
  // (PUT + re-read) settles. Previously cleared as soon as the optimistic
  // store update matched pendingSafety (before the PUT response arrived),
  // which let a concurrent loadConfig() overwrite the UI mid-flight.
  const [pendingSafety, setPendingSafety] = useState<SafetyLevel | null>(null);
  // Keyboard cursor: set on arrow-key navigation, cleared on commit or blur-out.
  const [highlighted, setHighlighted] = useState<SafetyLevel | null>(null);

  const [addingFolder, setAddingFolder] = useState(false);
  const [addingCommand, setAddingCommand] = useState(false);

  function handleSetSafety(v: SafetyLevel) {
    setPendingSafety(v);
    void setSafetyLive(v).finally(() => setPendingSafety(null));
  }
  function handleAddFolder(path: string) {
    setAddingFolder(false);
    void addFolderLive(path);
  }
  function handleAddCommand(cmd: string) {
    setAddingCommand(false);
    void addCommandLive(cmd.trim());
  }

  const effectiveSafety = pendingSafety ?? safety;
  const folderReach = USE_MOCKS ? null : describeReach(grantedAccess, 'folder');
  const commandReach = USE_MOCKS ? null : describeReach(grantedAccess, 'command');

  return (
    <div className={styles.section}>
      <PanelHeader title="Permissions" subtitle="Choose when Hachi needs your approval." />

      {/* The leash */}
      <div className={panelStyles.card}>
        <div className={styles.leashHeader}>
          <span className={styles.leashIcon}>
            <Icon name="leash" size={18} />
          </span>
          <h3 className={panelStyles.sectionHeading}>The leash</h3>
        </div>
        <div className={styles.leashSubtitle}>
          {highlighted
            ? 'Press Enter to apply the highlighted level.'
            : 'Select a safety level for your tasks.'}
        </div>

        {!configLoaded ? (
          <div className={styles.loadingState}>
            <Icon name="clock" size={14} />
            Loading…
          </div>
        ) : (
          <div
            role="radiogroup"
            aria-label="Safety level"
            className={styles.leashOptions}
            onKeyDown={(e) => {
              const ARROW = new Set([
                'ArrowDown',
                'ArrowUp',
                'ArrowRight',
                'ArrowLeft',
                'Home',
                'End',
              ]);
              if (ARROW.has(e.key)) {
                e.preventDefault();
                const current = highlighted ?? effectiveSafety;
                const idx = SAFETY_LEVELS.findIndex((lvl) => lvl.k === current);
                let nextIdx: number;
                if (e.key === 'Home') nextIdx = 0;
                else if (e.key === 'End') nextIdx = SAFETY_LEVELS.length - 1;
                else {
                  const dir = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? 1 : -1;
                  nextIdx = (idx + dir + SAFETY_LEVELS.length) % SAFETY_LEVELS.length;
                }
                const next = SAFETY_LEVELS[nextIdx];
                const container = e.currentTarget;
                setHighlighted(next.k);
                requestAnimationFrame(() => {
                  (
                    container?.querySelector(
                      `[data-safety-level="${next.k}"]`,
                    ) as HTMLElement | null
                  )?.focus();
                });
              } else if ((e.key === 'Enter' || e.key === ' ') && highlighted !== null) {
                e.preventDefault();
                handleSetSafety(highlighted);
                setHighlighted(null);
              }
            }}
            onBlur={(e) => {
              if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
                setHighlighted(null);
              }
            }}
          >
            {SAFETY_LEVELS.map((lvl) => {
              const committed = effectiveSafety === lvl.k;
              const isFocused = highlighted === lvl.k;
              return (
                // biome-ignore lint/a11y/useSemanticElements: a button with role radio gives the roving focus and arrow keys the group handles; a native radio would change the markup and styling
                <button
                  type="button"
                  key={lvl.k}
                  data-safety-level={lvl.k}
                  role="radio"
                  aria-checked={committed}
                  tabIndex={highlighted !== null ? (isFocused ? 0 : -1) : committed ? 0 : -1}
                  onClick={() => {
                    handleSetSafety(lvl.k);
                    setHighlighted(null);
                  }}
                  className={[
                    styles.leashOption,
                    committed ? styles.leashOptionSelected : styles.leashOptionUnselected,
                  ]
                    .filter(Boolean)
                    .join(' ')}
                  style={{
                    background: committed
                      ? 'var(--hachi-trust-tint)'
                      : isFocused
                        ? 'var(--hachi-cream)'
                        : 'var(--hachi-canvas)',
                  }}
                >
                  <span
                    aria-hidden="true"
                    className={[
                      styles.radioDot,
                      committed ? styles.radioDotSelected : styles.radioDotUnselected,
                    ]
                      .filter(Boolean)
                      .join(' ')}
                    style={{
                      borderRadius: '50%',
                      border: `2px solid ${committed ? 'var(--hachi-trust)' : 'var(--hachi-line)'}`,
                    }}
                  />
                  <div className={styles.leashOptionText}>
                    <div className={styles.tierName}>{lvl.name}</div>
                    <div className={styles.tierDesc}>{lvl.desc}</div>
                  </div>
                </button>
              );
            })}
          </div>
        )}

        {safetyNotice && (
          <div role="status" className={styles.levelNotice}>
            <Icon name="alert" size={15} />
            {safetyNotice}
          </div>
        )}

        {effectiveSafety === 'open' && (
          <div className={styles.openWarning}>
            <Icon name="alert" size={15} />
            Open lets Hachi act without asking, except for what you turn on under "Ask before…".
            Reserve it for trusted, sandboxed work.
          </div>
        )}

        <div className={styles.restartNote}>
          <Icon name="clock" size={13} />A new level also applies to open chats, after the reply
          that is running.
        </div>
      </div>

      {/* Ask before… */}
      <div className={panelStyles.card}>
        <h3 className={styles.askHeading}>Ask before…</h3>
        <p className={styles.askNote}>
          At the Standard and Open levels, Hachi asks before it sends or deletes, and refuses when
          nobody can answer, such as in a schedule. Turning a rule off allows nothing that the level
          itself asks about. Hachi recognizes common commands and scripts, but it can't tell what
          another program does once it runs. Opening a web page doesn't count as sending. If the
          spending rule is off, a task goes on over its own cap without asking. The caps for a
          conversation and for a day always end a task.
        </p>
        {askRules.length === 0 ? (
          <div className={styles.askEmpty}>No rules loaded.</div>
        ) : (
          askRules.map((rule, idx) => (
            <div
              key={rule.id}
              className={[
                styles.askRule,
                idx < askRules.length - 1 ? styles.askRuleDivided : styles.askRuleLast,
              ]
                .filter(Boolean)
                .join(' ')}
            >
              <div className={styles.askRuleText}>
                <div className={styles.askRuleLabel}>{rule.label}</div>
              </div>
              <Switch
                checked={rule.on}
                onChange={() => void setAskRuleLive(rule.id, !rule.on)}
                ariaLabel={rule.label}
              />
            </div>
          ))
        )}
      </div>

      {/* Operator: folders, commands & tools */}
      {operator && (
        <div className={panelStyles.card}>
          <div className={styles.reachHeader}>
            <span className={styles.reachIcon}>
              <Icon name="cpu" size={18} />
            </span>
            <h3 className={panelStyles.sectionHeading}>Folders, commands &amp; tools</h3>
            <span className={styles.operatorBadge}>operator</span>
          </div>
          <div className={styles.reachSubtitle}>
            What Hachi may use without asking. A change also counts in open chats.
          </div>

          <div className={styles.folderLabel}>Folders Hachi may use</div>
          <div className={styles.folderList}>
            {allowedFolders.map((folder) => (
              <Chip key={folder} value={folder} onRemove={(f) => void removeFolderLive(f)} />
            ))}
            {folderReach ? (
              <span className={styles.reachNote}>{folderReach}</span>
            ) : addingFolder ? (
              <InlineInput
                placeholder="~/path/to/folder"
                onConfirm={handleAddFolder}
                onCancel={() => setAddingFolder(false)}
              />
            ) : (
              <AddChipButton label="folder" onClick={() => setAddingFolder(true)} />
            )}
          </div>

          <div className={styles.commandLabel}>Commands allowed</div>
          <div className={styles.commandList}>
            {allowedCommands.map((cmd) => (
              <Chip key={cmd} value={cmd} onRemove={(c) => void removeCommandLive(c)} />
            ))}
            {commandReach ? (
              <span className={styles.reachNote}>{commandReach}</span>
            ) : addingCommand ? (
              <InlineInput
                placeholder="command name"
                onConfirm={handleAddCommand}
                onCancel={() => setAddingCommand(false)}
              />
            ) : (
              <AddChipButton label="command" onClick={() => setAddingCommand(true)} />
            )}
          </div>

          <div className={styles.toolsLabel}>Tools</div>
          {opTools.map((tool, idx) => (
            <div
              key={tool.id}
              className={[
                styles.toolRow,
                idx < opTools.length - 1 ? styles.toolRowDivided : styles.toolRowLast,
              ]
                .filter(Boolean)
                .join(' ')}
            >
              <div className={styles.toolText}>
                <div className={styles.toolName}>{tool.label}</div>
                <div className={styles.toolScope}>{tool.scope}</div>
              </div>
              <Switch
                checked={tool.on}
                onChange={() => void toggleOpToolLive(tool.id)}
                ariaLabel={tool.label}
              />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

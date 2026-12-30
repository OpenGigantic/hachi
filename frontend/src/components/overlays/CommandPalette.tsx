// ============================================================
// CommandPalette: global ⌘K / Ctrl+K overlay
// ============================================================

import { useNavigate } from '@tanstack/react-router';
import {
  type KeyboardEvent as ReactKeyboardEvent,
  type Ref,
  useEffect,
  useRef,
  useState,
} from 'react';
import { useConversationSearch } from '../../lib/hooks/useConversationSearch';
import { useFocusTrap } from '../../lib/hooks/useFocusTrap';
import { useTaskStarter } from '../../lib/hooks/useTaskStarter';
import { useStore } from '../../lib/store/store';
import { fmtDate } from '../../lib/ui/format';
import { SETTINGS_SECTIONS } from '../../lib/ui/settingsSections';
import { Icon } from '../icons/Icon';
import styles from './CommandPalette.module.css';

// ---- nav route map ----
const navRoutes: Record<string, string> = {
  home: '/',
  work: '/work',
  approvals: '/approvals',
  memory: '/memory',
  skills: '/skills',
  og: '/og',
  authoring: '/authoring',
  integrations: '/integrations',
  review: '/review',
  settings: '/settings',
};

function safeRoute(key: string): string {
  const route = navRoutes[key];
  if (!route && import.meta.env.DEV) {
    console.warn('[CommandPalette] unknown nav key:', key);
  }
  return route ?? '/';
}

const navMeta = [
  { key: 'home', label: 'Home', icon: 'home' },
  { key: 'work', label: 'Work', icon: 'work' },
  { key: 'approvals', label: 'The leash', icon: 'leash' },
  { key: 'memory', label: 'Memory', icon: 'memory' },
  { key: 'skills', label: 'The library', icon: 'skills' },
  { key: 'og', label: 'OG explorer', icon: 'network' },
  { key: 'authoring', label: 'Authoring', icon: 'file-code' },
  { key: 'integrations', label: 'Integrations', icon: 'plug' },
  { key: 'review', label: 'Review', icon: 'eye' },
  { key: 'settings', label: 'Settings', icon: 'settings' },
];

// ---- fuzzy scorer ----
// Subsequence match: every char of query must appear in label in order.
// Score: +3 word-start, +2 consecutive, +1 plain match; -0.1 per gap char.
// Returns -1 for no match.
export function fuzzyScore(query: string, label: string): number {
  if (!query) return 0;
  const q = query.toLowerCase();
  const l = label.toLowerCase();
  let qi = 0;
  let score = 0;
  let prev = -2; // initialize so first char gap is 0
  for (let li = 0; li < l.length && qi < q.length; li++) {
    if (l[li] === q[qi]) {
      const isWordStart = li === 0 || l[li - 1] === ' ' || l[li - 1] === '-';
      const isConsecutive = prev === li - 1;
      const charScore = isWordStart ? 3 : isConsecutive ? 2 : 1;
      const gapPenalty = Math.max(0, li - prev - 1) * 0.1;
      score += charScore - gapPenalty;
      prev = li;
      qi++;
    }
  }
  return qi === q.length ? score : -1;
}

// ---- recent commands (localStorage) ----
const RECENTS_KEY = 'hachi.palette.recents';
const MAX_RECENTS = 5;

function getRecents(): string[] {
  try {
    return JSON.parse(localStorage.getItem(RECENTS_KEY) ?? '[]');
  } catch {
    return [];
  }
}

function pushRecent(label: string) {
  const prev = getRecents().filter((l) => l !== label);
  const next = [label, ...prev].slice(0, MAX_RECENTS);
  try {
    localStorage.setItem(RECENTS_KEY, JSON.stringify(next));
  } catch {
    /* quota */
  }
}

export function CommandPalette() {
  const open = useStore((s) => s.palette.open);
  const closePalette = useStore((s) => s.closePalette);
  const openPalette = useStore((s) => s.openPalette);
  // Keep the return target outside the dialog's Strict Mode remount (BB-294).
  const trapRef = useFocusTrap<HTMLDivElement>(open);

  // Global ⌘K / Ctrl+K toggle + Esc to close
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (e.isComposing) return;
      if ((e.metaKey || e.ctrlKey) && (e.key === 'k' || e.key === 'K')) {
        e.preventDefault();
        if (open) {
          closePalette();
        } else if (!document.querySelector('[aria-modal="true"]')) {
          openPalette();
        }
      } else if (open && e.key === 'Escape') {
        e.preventDefault();
        closePalette();
      }
    };
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
  }, [open, closePalette, openPalette]);

  return open ? <PaletteDialog trapRef={trapRef} /> : null;
}

function PaletteDialog({ trapRef }: { trapRef: Ref<HTMLDivElement> }) {
  const query = useStore((s) => s.palette.query);
  const closePalette = useStore((s) => s.closePalette);
  const setPaletteQuery = useStore((s) => s.setPaletteQuery);
  const openSetup = useStore((s) => s.openSetup);
  const simulateReconnect = useStore((s) => s.simulateReconnect);
  const openRun = useStore((s) => s.openRun);
  const { start, reason } = useTaskStarter();
  const showToast = useStore((s) => s.showToast);
  const sessions = useStore((s) => s.sessions);
  const switchSession = useStore((s) => s.switchSession);
  const [activeIndex, setActiveIndex] = useState(0);
  const navigate = useNavigate();
  const inputRef = useRef<HTMLInputElement>(null);

  const pq = query.trim().toLowerCase();
  const matches = useConversationSearch(query);

  const go = (route: string) => {
    closePalette();
    navigate({ to: route });
  };

  const execItem = (item: PaletteItemData) => {
    // What was said in a conversation doesn't belong in the browser's storage.
    if (!item.detail) pushRecent(item.label);
    item.go();
  };

  const placesAll: PaletteItemData[] = navMeta.map((n) => ({
    label: `Go to ${n.label}`,
    icon: n.icon,
    shortcut: null,
    go: () => go(safeRoute(n.key)),
  }));

  const settingsAll: PaletteItemData[] = SETTINGS_SECTIONS.map((section) => ({
    label: `Settings: ${section.label}`,
    icon: section.icon,
    shortcut: null,
    go: () => go(section.path),
  }));

  const actionsAll: PaletteItemData[] = [
    { label: 'Start a new task', icon: 'plus', shortcut: null, go: () => go('/') },
    {
      label: 'Watch a live run',
      icon: 'eye',
      shortcut: null,
      go: () => {
        openRun(undefined, 'home');
        go('/run');
      },
    },
    {
      label: 'Create a routine',
      icon: 'repeat',
      shortcut: null,
      go: () => {
        if (reason) {
          showToast(reason, 'blocked');
          go('/');
          return;
        }
        closePalette();
        start('Every weekday at 8, summarize my inbox and message me the urgent ones');
      },
    },
    {
      label: 'Tighten a spend limit',
      icon: 'dollar',
      shortcut: null,
      go: () => go('/settings/spending'),
    },
    { label: 'Connect an account', icon: 'plug', shortcut: null, go: () => go('/integrations') },
    {
      label: 'Re-run setup',
      icon: 'sparkles',
      shortcut: null,
      go: () => {
        closePalette();
        openSetup();
      },
    },
    {
      label: 'Preview the reconnecting state',
      icon: 'refresh',
      shortcut: null,
      go: () => {
        closePalette();
        simulateReconnect();
      },
    },
  ];

  const recentSessions: PaletteItemData[] = sessions.slice(0, 3).map((sess) => ({
    label: sess.title,
    icon: 'chat',
    shortcut: null,
    go: () => {
      switchSession(sess.id);
      closePalette();
      navigate({ to: '/' });
    },
  }));

  const saidItems: PaletteItemData[] = matches.map((match) => ({
    id: match.session_id,
    label: match.excerpt,
    detail: [match.title, fmtDate(Date.parse(match.said_at))].filter(Boolean).join(' · '),
    icon: 'chat',
    shortcut: null,
    go: () => {
      closePalette();
      navigate({ to: '/', search: { session: match.session_id } });
    },
  }));

  // Fuzzy filter + sort; score > 0 means "matches"
  const fuzzyFilt = <T extends { label: string }>(arr: T[]): T[] => {
    if (!pq) return arr;
    return arr
      .map((x) => ({ x, score: fuzzyScore(pq, x.label) }))
      .filter(({ score }) => score >= 0)
      .sort((a, b) => b.score - a.score)
      .map(({ x }) => x);
  };

  // When query is empty, show recent commands first (from localStorage)
  const recentLabels = pq ? [] : getRecents();
  const allItems = [...placesAll, ...settingsAll, ...actionsAll, ...recentSessions];
  const recentItemsAll = recentLabels
    .map((lbl) => allItems.find((i) => i.label === lbl))
    .filter((item) => item !== undefined);

  const paletteGroups = [
    { title: 'Recent', items: recentItemsAll },
    { title: 'Go to', items: fuzzyFilt(placesAll) },
    // Only in a search, so that the first look stays short.
    { title: 'Settings', items: pq ? fuzzyFilt(settingsAll) : [] },
    { title: 'Do', items: fuzzyFilt(actionsAll) },
    { title: pq ? 'Recent' : 'Conversations', items: fuzzyFilt(recentSessions) },
    { title: 'Said in conversations', items: saidItems },
  ].filter((group) => group.items.length > 0);

  const flatItems = paletteGroups.flatMap((g) => g.items);
  const count = flatItems.length;
  const selectedIndex = flatItems[activeIndex] ? activeIndex : 0;

  const handleQueryChange = (v: string) => {
    setPaletteQuery(v);
    setActiveIndex(0); // reset to first when query changes
  };

  const handleKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.target !== inputRef.current || e.nativeEvent.isComposing || !count) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const step = e.key === 'ArrowDown' ? 1 : -1;
      setActiveIndex((selectedIndex + step + count) % count);
    } else if (e.key === 'Enter') {
      e.preventDefault();
      execItem(flatItems[selectedIndex]);
    }
  };

  let flatIdx = 0;

  return (
    <div
      ref={trapRef}
      role="dialog"
      aria-modal="true"
      aria-label="Command palette"
      className={styles.backdrop}
      onKeyDown={handleKeyDown}
      onClick={(event) => {
        if (event.target === event.currentTarget) closePalette();
      }}
    >
      <div className={styles.panel}>
        <div className={styles.search}>
          <Icon name="search" size={18} />
          <input
            ref={inputRef}
            className={styles.input}
            value={query}
            onChange={(e) => handleQueryChange(e.target.value)}
            placeholder="Search commands and conversations"
            autoComplete="off"
            role="combobox"
            aria-label="Search commands"
            aria-describedby={count ? 'palette-help' : undefined}
            aria-expanded={count > 0}
            aria-controls="palette-listbox"
            aria-autocomplete="list"
            aria-activedescendant={count ? `palette-item-${selectedIndex}` : undefined}
          />
          {query && (
            <button
              type="button"
              className={styles.control}
              aria-label="Clear search"
              onClick={() => {
                handleQueryChange('');
                inputRef.current?.focus();
              }}
            >
              Clear
            </button>
          )}
        </div>

        <div
          id="palette-listbox"
          role="listbox"
          aria-label="Commands"
          className={`hachi-scroll ${styles.list}`}
          hidden={!count}
        >
          {paletteGroups.map((grp) => (
            <fieldset key={grp.title} className={styles.group}>
              <legend className={styles.groupLabel}>{grp.title}</legend>
              {grp.items.map((item) => {
                const idx = flatIdx++;
                return (
                  <PaletteItem
                    key={item.id ?? item.label}
                    item={item}
                    id={`palette-item-${idx}`}
                    active={selectedIndex === idx}
                    onHover={() => setActiveIndex(idx)}
                    onActivate={() => execItem(item)}
                  />
                );
              })}
            </fieldset>
          ))}
        </div>
        <div className={styles.footer}>
          <span role="status">
            {count
              ? `${count} ${count === 1 ? 'result' : 'results'}`
              : 'No matches. Try another search.'}
          </span>
          {count > 0 && (
            <span id="palette-help" className={styles.help}>
              <span>Arrow keys to move</span>
              <span>
                <kbd>Enter</kbd> to select
              </span>
              <span>
                <kbd>Esc</kbd> to close
              </span>
            </span>
          )}
        </div>
        <button
          type="button"
          className={`${styles.control} ${styles.close}`}
          aria-label="Close command palette"
          onClick={closePalette}
        >
          <Icon name="x" size={18} />
        </button>
      </div>
    </div>
  );
}

interface PaletteItemData {
  /** Tells apart items that can have the same label. */
  id?: string;
  label: string;
  /** A second, quieter line. */
  detail?: string;
  icon: string;
  shortcut: string | null;
  go: () => void;
}

function PaletteItem({
  item,
  id,
  active,
  onHover,
  onActivate,
}: {
  item: PaletteItemData;
  id: string;
  active: boolean;
  onHover: () => void;
  onActivate: () => void;
}) {
  const ref = useRef<HTMLButtonElement>(null);

  // Scroll into view when this item becomes active via keyboard
  useEffect(() => {
    if (active) ref.current?.scrollIntoView({ block: 'nearest' });
  }, [active]);

  return (
    <button
      ref={ref}
      id={id}
      type="button"
      role="option"
      tabIndex={-1}
      className={styles.option}
      aria-selected={active}
      // onMouseDown prevents the input from losing focus on click
      onMouseDown={(e) => e.preventDefault()}
      onClick={onActivate}
      onMouseMove={active ? undefined : onHover}
    >
      <Icon name={item.icon} size={17} />
      <span className={styles.label}>
        {item.label}
        {item.detail && <span className={styles.detail}>{item.detail}</span>}
      </span>
      {item.shortcut && <kbd>{item.shortcut}</kbd>}
      <Icon name="enter" size={16} className={styles.enter} />
    </button>
  );
}

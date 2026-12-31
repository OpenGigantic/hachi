// useSlashMenu: the "/" command menu's state and the keys it handles.

import type React from 'react';
import { useCallback, useEffect, useState } from 'react';

// ---- slash command items (prototype renderVals lines 2214–2219) ------
// /routine, /dry-run, /budget, /delegate, /plan are not listed: no backend endpoint
// exists for any of them (see docs/bug-bank.md BB-50). Only list commands with a
// real 1:1 backing: /model, /memory, /remember (gateway slash commands) and
// /sessions (a real client-side action via handleSlashPick).

export const SLASH_ITEMS = [
  { cmd: '/model', desc: 'change the AI model' },
  { cmd: '/memory', desc: 'search stored memory' },
  { cmd: '/remember', desc: 'save a fact to memory' },
  { cmd: '/sessions', desc: 'switch to a previous session' },
];

export type SlashItemData = (typeof SLASH_ITEMS)[number];

interface SlashMenuOptions {
  composer: string;
  slashOpen: boolean;
  setComposer: (value: string) => void;
  /** Without a picker to open, as on a phone, /sessions isn't listed (BB-50). */
  onOpenSessionsPicker?: () => void;
}

export interface SlashMenu {
  filtered: SlashItemData[];
  menuVisible: boolean;
  slashIdx: number;
  handleSlashPick: (cmd: string) => void;
  /** Handles a key for the menu; returns true when the menu used it. */
  handleMenuKey: (e: React.KeyboardEvent<HTMLTextAreaElement>) => boolean;
}

/** Return the item Enter should pick, falling back to the first before the highlight is set. */
export function pickSlashItem(
  filtered: SlashItemData[],
  slashIdx: number,
): SlashItemData | undefined {
  return filtered[slashIdx] ?? filtered[0];
}

export function useSlashMenu({
  composer,
  slashOpen,
  setComposer,
  onOpenSessionsPicker,
}: SlashMenuOptions): SlashMenu {
  const [slashIdx, setSlashIdx] = useState(-1);
  const [slashDismissed, setSlashDismissed] = useState(false);

  // Reset slashDismissed veto whenever the user clears the slash prefix
  useEffect(() => {
    if (!composer.startsWith('/')) setSlashDismissed(false);
  }, [composer]);

  const firstToken = composer.startsWith('/') ? composer.split(' ')[0] : '';
  const filtered = SLASH_ITEMS.filter(
    (i) => i.cmd.startsWith(firstToken) && (onOpenSessionsPicker || i.cmd !== '/sessions'),
  );
  // Once a space follows the command, you're typing its argument, so the menu
  // closes and Enter sends (BB-200).
  const commandComplete = composer.startsWith('/') && composer.includes(' ');
  const menuVisible = slashOpen && !slashDismissed && !commandComplete && filtered.length > 0;

  // Drive slashIdx: 0 when menu opens or filtered list changes, -1 when hidden
  // biome-ignore lint/correctness/useExhaustiveDependencies: a change in the filtered count resets the highlight to the first item
  useEffect(() => {
    setSlashIdx(menuVisible ? 0 : -1);
  }, [menuVisible, filtered.length]);

  const handleSlashPick = useCallback(
    (cmd: string) => {
      if (cmd === '/sessions') {
        setComposer('');
        setSlashIdx(-1);
        onOpenSessionsPicker?.();
        return;
      }
      setComposer(`${cmd} `);
      setSlashIdx(-1);
    },
    [setComposer, onOpenSessionsPicker],
  );

  function handleMenuKey(e: React.KeyboardEvent<HTMLTextAreaElement>): boolean {
    if (!menuVisible) return false;
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setSlashIdx((i) => Math.min(i + 1, Math.max(0, filtered.length - 1)));
      return true;
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault();
      setSlashIdx((i) => Math.max(i - 1, 0));
      return true;
    }
    if (e.key === 'Enter') {
      e.preventDefault();
      const pick = pickSlashItem(filtered, slashIdx);
      if (pick) handleSlashPick(pick.cmd);
      return true;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      setSlashDismissed(true);
      return true;
    }
    return false;
  }

  return { filtered, menuVisible, slashIdx, handleSlashPick, handleMenuKey };
}

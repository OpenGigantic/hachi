// The phone top bar's slot, shared by the shell, which places it, and the page on
// screen, which fills it.

import { createContext } from 'react';

export interface TopBarSlotState {
  slot: HTMLElement | null;
  setSlot: (el: HTMLElement | null) => void;
}

export const TopBarSlotContext = createContext<TopBarSlotState | null>(null);

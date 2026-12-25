import { useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { TopBarSlotContext } from './topBarSlotContext';

export interface TopBarSlotProviderProps {
  children: ReactNode;
}

/** Lets the phone top bar and the page below it share the bar's slot. */
export function TopBarSlotProvider({ children }: TopBarSlotProviderProps) {
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  const value = useMemo(() => ({ slot, setSlot }), [slot]);
  return <TopBarSlotContext.Provider value={value}>{children}</TopBarSlotContext.Provider>;
}

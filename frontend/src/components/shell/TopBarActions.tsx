import { useContext } from 'react';
import type { ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { TopBarSlotContext } from './topBarSlotContext';

export interface TopBarActionsProps {
  children: ReactNode;
}

/** Shows a page's buttons in the phone top bar, and nothing while there is no top bar. */
export function TopBarActions({ children }: TopBarActionsProps) {
  const slot = useContext(TopBarSlotContext)?.slot;
  return slot ? createPortal(children, slot) : null;
}

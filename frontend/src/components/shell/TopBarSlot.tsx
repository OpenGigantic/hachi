import { useContext } from 'react';
import { TopBarSlotContext } from './topBarSlotContext';
import styles from './TopBarSlot.module.css';

/** The end of the phone top bar, where the page on screen puts its buttons. */
export function TopBarSlot() {
  const setSlot = useContext(TopBarSlotContext)?.setSlot;
  return <div ref={setSlot} className={styles.slot} />;
}

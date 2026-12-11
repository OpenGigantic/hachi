// SlashMenu: the "/" command popup above the composer.

import { SlashItem } from './SlashItem';
import type { SlashItemData } from './useSlashMenu';
import styles from './SlashMenu.module.css';

interface SlashMenuProps {
  items: SlashItemData[];
  activeIndex: number;
  onPick: (cmd: string) => void;
}

export function SlashMenu({ items, activeIndex, onPick }: SlashMenuProps) {
  return (
    <div
      id="hachi-slash-listbox"
      className={styles.menu}
      role="listbox"
      aria-label="Slash commands"
    >
      {items.map((item, idx) => (
        <SlashItem
          key={item.cmd}
          id={`slash-item-${idx}`}
          cmd={item.cmd}
          desc={item.desc}
          active={idx === activeIndex}
          onPick={() => onPick(item.cmd)}
        />
      ))}
    </div>
  );
}

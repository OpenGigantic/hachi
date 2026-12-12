// ActionCardRow: the collapsible tool-call/status card rendered under a
// Hachi message.

import React, { useEffect, useState } from 'react';
import { useStore } from '../../../lib/store/store';
import { Icon } from '../../../components/icons/Icon';
import type { ActionCard } from '../../../lib/data/types';
import { fmtUSD } from '../../../lib/ui/format';
import { statusMeta } from '../../../lib/ui/status';
import styles from './ActionCardRow.module.css';

interface ActionCardRowProps {
  card: ActionCard;
  msgId: number;
  operator: boolean;
}

export const ActionCardRow = React.memo(function ActionCardRow({
  card,
  msgId,
  operator,
}: ActionCardRowProps) {
  const toggleCard = useStore((s) => s.toggleCard);
  // In operator mode, cards start expanded; otherwise start collapsed.
  // Local expanded state is layered on top of the store-level `expanded` flag.
  const [localExpanded, setLocalExpanded] = useState(operator ? true : card.expanded);

  // Sync when card.expanded changes (e.g. operator toggle)
  useEffect(() => {
    setLocalExpanded(operator ? true : card.expanded);
  }, [card.expanded, operator]);

  const sm = statusMeta(card.status);
  const isExpanded = localExpanded;
  const rot = isExpanded ? 180 : 0;

  function handleToggle() {
    setLocalExpanded((v) => !v);
    toggleCard(msgId, card.key);
  }

  return (
    <div className={styles.card}>
      <button type="button" onClick={handleToggle} className={styles.header}>
        {/* icon */}
        <span className={styles.cardIcon}>
          <Icon name={card.icon} size={16} />
        </span>

        {/* title + operator tool sig */}
        <div className={styles.heading}>
          <div className={styles.title}>{card.title}</div>
          {operator && card.tool && <div className={styles.toolName}>{card.tool}</div>}
        </div>

        {/* status pill */}
        <span className={styles.statusBadge} style={{ background: sm.bg, color: sm.fg }}>
          <span className={styles.statusDot} style={{ background: sm.dot }} />
          {sm.text}
        </span>

        {/* cost */}
        {card.cost > 0 && <span className={styles.cost}>{fmtUSD(card.cost)}</span>}

        {/* chevron */}
        <span className={styles.chevron} style={{ transform: `rotate(${rot}deg)` }}>
          <Icon name="chevron-down" size={15} />
        </span>
      </button>

      {/* expanded detail */}
      {isExpanded && card.detail && <div className={styles.detail}>{card.detail}</div>}
    </div>
  );
});

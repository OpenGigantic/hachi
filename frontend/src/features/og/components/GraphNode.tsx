import type React from 'react';
import { Icon } from '../../../components/icons/Icon';
import type { OgNode } from '../../../lib/data/types';
import { shortLabel } from '../layout';
import { OG_COLOR, OG_KIND_ICON } from '../nodeKinds';
import styles from './GraphNode.module.css';

interface GraphNodeProps {
  node: OgNode;
  at: { x: number; y: number };
  radius: number;
  selected: boolean;
  /** False when another node is hovered, focused, or selected and this one isn't its neighbor. */
  lit: boolean;
  setOgSel: (id: string) => void;
  setOgHover: (id: string | null) => void;
  onKeyDown: (e: React.KeyboardEvent, nodeId: string) => void;
}

/** One node of the graph: a circle sized by its full tokens, its index tokens, kind, and name. */
export function GraphNode({
  node: n,
  at: p,
  radius: r,
  selected: sel,
  lit,
  setOgSel,
  setOgHover,
  onKeyDown,
}: GraphNodeProps) {
  const color = OG_COLOR[n.kind] ?? 'var(--hachi-muted)';
  const nameY = p.y + r + 13;

  return (
    // biome-ignore lint/a11y/useSemanticElements: an SVG node can't be a native button; the <g> takes its role and keys
    <g
      data-id={n.id}
      tabIndex={0}
      role="button"
      aria-label={`${n.name} (${n.kind}): index ${n.index} tokens, full ${n.full} tokens${sel ? ', selected' : ''}`}
      aria-pressed={sel}
      className={styles.node}
      onClick={() => setOgSel(n.id)}
      onMouseEnter={() => setOgHover(n.id)}
      onMouseLeave={() => setOgHover(null)}
      onFocus={() => setOgHover(n.id)}
      onBlur={() => setOgHover(null)}
      onKeyDown={(e) => onKeyDown(e, n.id)}
    >
      <title>{n.name}</title>
      {/* focus ring: visible when keyboard-focused */}
      <circle
        cx={p.x}
        cy={p.y}
        r={r + 9}
        fill="none"
        stroke="var(--hachi-brand)"
        strokeWidth={2}
        opacity={0}
        className={['og-focus-ring', styles.focusRing].filter(Boolean).join(' ')}
      />
      {/* selection glow ring */}
      <circle cx={p.x} cy={p.y} r={r + 6} fill={color} opacity={sel ? 0.18 : 0} />
      {/* node circle */}
      <circle
        cx={p.x}
        cy={p.y}
        r={r}
        fill="var(--hachi-surface)"
        stroke={color}
        strokeWidth={sel ? 2.5 : 1.6}
        opacity={lit ? 1 : 0.35}
        style={sel ? { filter: `drop-shadow(0 0 7px ${color})` } : undefined}
      />
      {/* index token count */}
      {/* biome-ignore lint/a11y/noAriaHiddenOnFocusable: SVG text isn't focusable; the node's aria-label already says this */}
      <text
        x={p.x}
        y={p.y + 4}
        textAnchor="middle"
        fontSize={11}
        fontWeight={500}
        fill={color}
        opacity={lit ? 1 : 0.4}
        className={styles.tokens}
        aria-hidden="true"
      >
        {n.index}
      </text>
      {/* WCAG 1.4.1: node kind is currently color-only (amber/slate/navy);
          this small badge repeats it as a shape so it doesn't rely on hue alone. */}
      {/* biome-ignore lint/a11y/noAriaHiddenOnFocusable: this <g> has no tabindex, so it isn't focusable; the node's aria-label names the kind */}
      <g
        transform={`translate(${p.x + r * 0.5}, ${p.y - r * 0.5 - 6})`}
        className={styles.kindBadge}
        opacity={lit ? 1 : 0.4}
        aria-hidden="true"
      >
        <circle r={7} fill="var(--hachi-surface)" stroke={color} strokeWidth={1} />
        <g transform="translate(-5, -5)">
          <Icon name={OG_KIND_ICON[n.kind] ?? 'file'} size={10} style={{ color }} />
        </g>
      </g>
      {/* label below node */}
      {/* biome-ignore lint/a11y/noAriaHiddenOnFocusable: SVG text isn't focusable; the node's aria-label already says this */}
      <text
        x={p.x}
        y={nameY}
        textAnchor="middle"
        fontSize={13}
        fill="var(--hachi-ink)"
        opacity={lit ? 1 : 0.4}
        className={styles.label}
        aria-hidden="true"
      >
        {shortLabel(n.name)}
      </text>
    </g>
  );
}

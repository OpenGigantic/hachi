import type { CSSProperties } from 'react';
import { useWindowInUse } from '../../lib/hooks/useWindowInUse';
import { LoyalLoop } from '../ui/LoyalLoop';
import styles from './HachiMascot.module.css';
import { useBlink } from './useBlink';

export type MascotState = 'on-watch' | 'working' | 'done' | 'blocked' | 'resting';

export interface HachiMascotProps {
  state: MascotState;
  pose?: keyof typeof FRAMES;
  /** The face occupies a 16 by 15 box at scale 1. */
  scale?: number;
  /** Show the loyal loop while working or a floating z while resting. */
  decor?: boolean;
  reduceMotion?: boolean;
  style?: CSSProperties;
}

const FRAMES = {
  face: { x: 0, width: 24, height: 22.5 },
  sitting: { x: -1, width: 36, height: 38 },
  lying: { x: -2, width: 48, height: 26 },
};

const EYES = {
  'on-watch': 'M5 10h3v3H5z M16 10h3v3h-3z',
  working: 'M6 10h3v3H6z M17 10h3v3h-3z',
  blocked: 'M5 11h3v3H5z M16 11h3v3h-3z',
  done: 'M4 12v-1h1v-1h3v1h1v1H8v-1H5v1z M15 12v-1h1v-1h3v1h1v1h-1v-1h-3v1z',
  resting: 'M4 11h1v1h3v-1h1v2H4z M15 11h1v1h3v-1h1v2h-5z',
};

function Ears({ state }: { state: MascotState }) {
  if (state === 'blocked') {
    return (
      <>
        <path d="M0 12V6H1V5H3V4H8V9H3V12Z M24 12V6H23V5H21V4H16V9H21V12Z" />
        <path className={styles.shade} d="M1 10V7H2V6H5V8H3V10Z M23 10V7H22V6H19V8H21V10Z" />
      </>
    );
  }
  return (
    <>
      <path d="M1 10V2H2V1H3V0H5V1H6V2H7V3H8V4H9V7H5V10Z M23 10V2H22V1H21V0H19V1H18V2H17V3H16V4H15V7H19V10Z" />
      <path
        className={styles.shade}
        d="M2 8V3H3V2H5V3H6V4H7V5H5V6H4V7H3V8Z M22 8V3H21V2H19V3H18V4H17V5H19V6H20V7H21V8Z"
      />
      <path className={styles.cream} d="M3 6V3H4V4H5V5H4V6Z M21 6V3H20V4H19V5H20V6Z" />
    </>
  );
}

function Face({ state }: { state: MascotState }) {
  return (
    <g>
      <Ears state={state} />
      <path d="M8 4H16V5H19V6H21V8H22V10H23V12H24V16H23V18H21V19H19V20H17V21H15V22H9V21H7V20H5V19H3V18H1V16H0V12H1V10H2V8H3V6H5V5H8Z" />
      <path
        className={styles.shade}
        d="M0 15H2V16H22V15H24V16H23V18H21V19H19V20H17V21H15V22H9V21H7V20H5V19H3V18H1V16H0Z"
      />
      <path
        className={styles.cream}
        d="M11 6H13V11H14V12H15V13H17V14H20V13H22V12H23V16H22V17H20V18H18V19H16V20H15V21H9V20H8V19H6V18H4V17H2V16H1V12H2V13H4V14H7V13H9V12H10V11H11Z"
      />
      <path
        className={styles.cream}
        d={
          state === 'blocked'
            ? 'M4 10V9H6V8H8V9H7V10Z M20 10V9H18V8H16V9H17V10Z'
            : 'M5 8V7H6V6H8V8Z M19 8V7H18V6H16V8Z'
        }
      />
      <g className={styles.ink}>
        <g className={styles.eyes}>
          <path d={EYES[state]} />
          {state === 'on-watch' && (
            <path className={styles.cream} d="M5 10h1v1H5z M16 10h1v1h-1z" />
          )}
          {state === 'working' && <path className={styles.cream} d="M8 10h1v1H8z M19 10h1v1h-1z" />}
        </g>
        <path d="M10 13H14V14H13V15H11V14H10Z" />
        {state === 'working' ? (
          <>
            <path d="M9 16H15V18H14V19H10V18H9Z" />
            <path className={styles.tongue} d="M11 17H14V19H13V20H11Z" />
          </>
        ) : (
          state !== 'blocked' && (
            <path d="M11 16H13V17H11Z M8 16H9V17H11V18H8Z M16 16H15V17H13V18H16Z" />
          )
        )}
      </g>
    </g>
  );
}

function Sitting() {
  return (
    <>
      {/* The curled tail sits behind the haunch and the cream bib. */}
      <path d="M18 31H22V28H25V26H23V24H22V20H23V18H25V17H30V18H32V20H33V22H34V27H33V29H32V31H30V32H28V33H18Z" />
      <path
        className={styles.cream}
        d="M23 24V20H24V19H26V18H29V19H31V21H32V25H31V27H29V28H26V27H28V26H29V24H28V23H26V24H25V25H24V24Z"
      />
      <path
        className={styles.shade}
        d="M5 17H19V20H21V23H22V26H24V28H25V33H24V35H23V36H4V34H3V29H4V23H5Z"
      />
      <path d="M5 23H20V25H21V27H23V29H24V33H23V34H19V29H18V35H5Z" />
      <path className={styles.cream} d="M7 22H17V27H16V29H15V31H14V34H10V31H9V29H8V27H7Z" />
      <path className={styles.collar} d="M5 19H19V23H16V24H8V23H5Z" />
      <path className={styles.tag} d="M11 23H13V24H14V26H13V27H11V26H10V24H11Z" />
      <path className={styles.shade} d="M4 33H11V37H3V35H4Z M13 33H20V35H21V37H13Z" />
      <path
        className={styles.cream}
        d="M5 32H10V36H4V34H5Z M14 32H18V33H19V34H20V36H14Z M21 33H24V34H25V36H21Z"
      />
    </>
  );
}

function Lying() {
  return (
    <>
      <path d="M30 19V13H32V9H33V7H35V6H40V7H42V9H43V11H44V17H43V19H41V21H38V22H32Z" />
      <path
        className={styles.cream}
        d="M33 13V10H34V8H36V7H39V8H41V10H42V14H41V16H39V17H37V16H38V15H39V12H38V11H36V12H35V13Z"
      />
      <path className={styles.shade} d="M14 13H35V14H38V16H40V21H39V23H36V24H14Z" />
      <path d="M16 11H32V12H35V13H37V15H39V20H37V22H18Z" />
      <path className={styles.collar} d="M22 11H24V19H23V22H20V20H21V16H22Z" />
      <path className={styles.cream} d="M20 20H29V19H31V21H34V23H20Z" />
      <path className={styles.shade} d="M1 19H10V25H0V21H1Z M15 19H23V20H25V22H26V25H15Z" />
      <path
        className={styles.cream}
        d="M2 20H8V21H9V24H1V22H2Z M17 20H22V21H24V22H25V24H16V21H17Z"
      />
      <path className={styles.shade} d="M3 23h1v1H3z M6 23h1v1H6z M18 23h1v1h-1z M21 23h1v1h-1z" />
    </>
  );
}

/**
 * The pixel dog. It breathes a few times when its state changes, and then only blinks.
 *
 * The surrounding status or welcome text describes the dog.
 */
export function HachiMascot({
  state,
  pose = 'face',
  scale = 3,
  decor = false,
  reduceMotion = false,
  style,
}: HachiMascotProps) {
  const unit = (Math.max(1, Math.min(16, scale)) * 2) / 3;
  const { x, width, height } = FRAMES[pose];
  const isInUse = useWindowInUse();
  const hasOpenEyes = state === 'on-watch' || state === 'working';
  const isBlinking = useBlink(isInUse && hasOpenEyes && !reduceMotion);
  return (
    <span
      className={styles.mascot}
      data-motion={reduceMotion ? undefined : state}
      data-paused={isInUse ? undefined : true}
      data-blink={isBlinking || undefined}
      style={style}
      aria-hidden="true"
    >
      {decor && state === 'working' && (
        <LoyalLoop size={unit * 7} label={null} tone="working" reduceMotion={reduceMotion} />
      )}
      {decor && state === 'resting' && (
        <span className={styles.sleep} style={{ fontSize: unit * 6 }}>
          z
        </span>
      )}
      <svg
        // A new element, because an animation that has ended starts again only on one.
        key={state}
        className={styles.sprite}
        viewBox={`${x} 0 ${width} ${height}`}
        width={width * unit}
        height={height * unit}
        shapeRendering="crispEdges"
        aria-hidden="true"
      >
        {pose === 'sitting' && <Sitting />}
        {pose === 'lying' && <Lying />}
        <Face state={state} />
      </svg>
    </span>
  );
}

import { HachiMascot, type MascotState } from '../../../components/brand/HachiMascot';
import type { JarvisStep } from '../steps';
import { JarvisMeshOrb, type OrbSceneMode } from './JarvisMeshOrb';
import styles from './StoryStage.module.css';

export interface StoryStageProps {
  step: JarvisStep;
  /** Moves Hachi and the orb while something is under way. */
  isRunning?: boolean;
}

const STAGES: Record<JarvisStep, { orb: OrbSceneMode; mascot: MascotState; caption: string }> = {
  install: {
    orb: 'assembling',
    mascot: 'on-watch',
    caption: 'A new companion is arriving on your Mac.',
  },
  models: {
    orb: 'bonding',
    mascot: 'on-watch',
    caption: 'Hachi befriended Jarvis so your Mac gets native vision and hands.',
  },
  permissions: {
    orb: 'permissions',
    mascot: 'on-watch',
    caption: 'macOS asks you to allow each of these.',
  },
  ready: { orb: 'ready', mascot: 'done', caption: 'Hachi and Jarvis are paired.' },
};

/** One row with Hachi, the Jarvis orb, and a caption. */
export function StoryStage({ step, isRunning = false }: StoryStageProps) {
  const { orb, mascot, caption } = STAGES[step];
  return (
    <div className={styles.stage}>
      <div className={styles.pair} aria-hidden="true">
        <HachiMascot
          state={isRunning ? 'working' : mascot}
          pose="sitting"
          scale={2}
          reduceMotion={!isRunning}
        />
        <JarvisMeshOrb mode={orb} isAnimated={isRunning} />
      </div>
      <p className={styles.caption}>{caption}</p>
    </div>
  );
}

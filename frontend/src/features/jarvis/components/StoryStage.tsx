import { useEffect, useState } from 'react';
import { HachiMascot, type MascotState } from '../../../components/brand/HachiMascot';
import { JarvisMeshOrb, type OrbSceneMode } from './JarvisMeshOrb';
import styles from './StoryStage.module.css';

export type OnboardingScene = 'install' | 'story' | 'permissions' | 'ready';

export interface StoryStageProps {
  scene: OnboardingScene;
  progress: number;
  grantedCount: number;
}

const STORY_BEATS = [
  'Hachi befriended Jarvis so your Mac gets native vision and hands.',
  'Jarvis reads text screens with Apple Neural Engine OCR in 60 ms, keeping text tasks pixel-free.',
  'Hachi plans each step while Jarvis glides across apps inside a Liquid Glass frame.',
  'You always hold the leash. Move your mouse or press Esc twice to take control back.',
];

function mascotStateForScene(scene: OnboardingScene): MascotState {
  switch (scene) {
    case 'install':
      return 'on-watch';
    case 'story':
      return 'working';
    case 'permissions':
      return 'on-watch';
    case 'ready':
      return 'done';
  }
}

function orbModeForScene(scene: OnboardingScene): OrbSceneMode {
  switch (scene) {
    case 'install':
      return 'assembling';
    case 'story':
      return 'bonding';
    case 'permissions':
      return 'permissions';
    case 'ready':
      return 'ready';
  }
}

export function StoryStage({ scene, progress, grantedCount }: StoryStageProps) {
  const [beatIndex, setBeatIndex] = useState(0);

  useEffect(() => {
    if (scene !== 'story') return;
    const timer = window.setInterval(() => {
      setBeatIndex((prev) => (prev + 1) % STORY_BEATS.length);
    }, 4200);
    return () => window.clearInterval(timer);
  }, [scene]);

  const caption =
    scene === 'install'
      ? 'A new companion is arriving on your Mac.'
      : scene === 'story'
        ? STORY_BEATS[beatIndex]
        : scene === 'permissions'
          ? 'Grant macOS permissions so Jarvis can see your chosen windows and act safely.'
          : 'Hachi and Jarvis are paired. Preview the Liquid Glass takeover whenever you are ready.';

  return (
    <div className={styles.stage} data-scene={scene}>
      <div className={styles.glassSheen} aria-hidden="true" />

      <div className={styles.characters}>
        {/* Hachi foxish mascot */}
        <div className={styles.hachiActor}>
          <div className={styles.hachiBounce}>
            <HachiMascot
              state={mascotStateForScene(scene)}
              pose="sitting"
              scale={3.1}
              decor={false}
            />
          </div>
          <span className={styles.actorTag}>hachi</span>
        </div>

        {/* Animated infinity / handshake bond */}
        <div className={styles.bondWrap} aria-hidden="true">
          <svg className={styles.bondSvg} viewBox="0 0 180 68" fill="none" aria-hidden="true">
            <path
              className={styles.bondTrack}
              d="M 14 34 C 38 6, 72 6, 90 34 C 108 62, 142 62, 166 34 C 142 6, 108 6, 90 34 C 72 62, 38 62, 14 34 Z"
            />
            <path
              className={
                scene === 'story' || scene === 'ready' ? styles.bondFlowActive : styles.bondFlowIdle
              }
              d="M 14 34 C 38 6, 72 6, 90 34 C 108 62, 142 62, 166 34 C 142 6, 108 6, 90 34 C 72 62, 38 62, 14 34 Z"
            />
            <circle className={styles.bondSparkLeft} cx="14" cy="34" r="3.5" />
            <circle className={styles.bondSparkRight} cx="166" cy="34" r="3.5" />
          </svg>
        </div>

        {/* Jarvis 3D geodesic mesh orb */}
        <div className={styles.jarvisActor}>
          <div className={styles.orbFloat}>
            <JarvisMeshOrb
              mode={orbModeForScene(scene)}
              progress={progress}
              grantedCount={grantedCount}
              size={146}
              label="Jarvis 3D geodesic mesh orb"
            />
          </div>
          <span className={styles.actorTag}>jarvis</span>
        </div>
      </div>

      <p className={styles.storyCaption} aria-live="polite">
        {caption}
      </p>
    </div>
  );
}

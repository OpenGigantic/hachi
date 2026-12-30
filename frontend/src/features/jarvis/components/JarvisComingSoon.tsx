import { useId } from 'react';
import { Button } from '../../../components/ui/Button';
import { Modal } from '../../../components/ui/Modal';
import { RoundIconButton } from '../../../components/ui/RoundIconButton';
import { useStore } from '../../../lib/store/store';
import styles from './JarvisComingSoon.module.css';
import { StoryStage } from './StoryStage';

const ABILITIES = [
  { title: 'Sees your screen', text: 'Ask about what is in front of you, in any app.' },
  { title: 'Uses your apps', text: 'It clicks and types for you, and asks before anything risky.' },
  { title: 'Listens when you want', text: 'Hold a key, say what to do, and let go.' },
];

/** A preview of Jarvis. `SummonJarvisModal` takes its place once Jarvis can be installed. */
export function JarvisComingSoon() {
  const isOpen = useStore((s) => s.jarvisOpen);
  const setJarvisOpen = useStore((s) => s.setJarvisOpen);
  const titleId = useId();
  if (!isOpen) return null;

  const close = () => setJarvisOpen(false);
  return (
    <Modal onClose={close} titleId={titleId} width={460}>
      <div className={styles.card}>
        <header className={styles.header}>
          <h2 id={titleId} className={styles.title}>
            Jarvis is coming soon
          </h2>
          <RoundIconButton icon="x" label="Close" onClick={close} />
        </header>
        <StoryStage step="models" isRunning />
        <ul className={styles.abilities}>
          {ABILITIES.map(({ title, text }) => (
            <li key={title}>
              <strong>{title}</strong>
              <span>{text}</span>
            </li>
          ))}
        </ul>
        <footer className={styles.footer}>
          <p>For Macs with Apple silicon.</p>
          <Button onClick={close}>Got it</Button>
        </footer>
      </div>
    </Modal>
  );
}

import { type ReactNode, useEffect, useRef } from 'react';
import { Button } from '../../../components/ui/Button';
import { RoundIconButton } from '../../../components/ui/RoundIconButton';
import type { JarvisStep } from '../steps';
import styles from './JarvisSetupLayout.module.css';

const STEPS: Array<{ id: JarvisStep; label: string }> = [
  { id: 'install', label: 'Install' },
  { id: 'models', label: 'Models' },
  { id: 'permissions', label: 'Permissions' },
  { id: 'ready', label: 'Ready' },
];

export interface FooterAction {
  label: string;
  onClick: () => void;
  /** Says that the action is under way. The button keeps the focus, so it isn't disabled. */
  isBusy?: boolean;
}

export interface JarvisSetupLayoutProps {
  titleId: string;
  step: JarvisStep;
  /** Until Jarvis is installed, only the first step is open. */
  isInstalled: boolean;
  onStep: (step: JarvisStep) => void;
  onClose: () => void;
  primary?: FooterAction;
  secondary?: FooterAction;
  /** The step's content, which is the only part that scrolls. */
  children: ReactNode;
}

const onClickOf = ({ onClick, isBusy }: FooterAction) => (isBusy ? undefined : onClick);

/** The frame of the setup dialog, the same size in every state of a window. */
export function JarvisSetupLayout({
  titleId,
  step,
  isInstalled,
  onStep,
  onClose,
  primary,
  secondary,
  children,
}: JarvisSetupLayoutProps) {
  const layoutRef = useRef<HTMLDivElement>(null);
  const primaryRef = useRef<HTMLButtonElement>(null);
  const lastFocusedRef = useRef<Element | null>(null);

  useEffect(() => {
    const layout = layoutRef.current;
    const remember = (event: FocusEvent) => {
      if (event.target instanceof Element) lastFocusedRef.current = event.target;
    };
    layout?.addEventListener('focusin', remember);
    return () => layout?.removeEventListener('focusin', remember);
  }, []);

  // When the button that had the focus goes away, the focus would leave the dialog.
  useEffect(() => {
    if (!lastFocusedRef.current || lastFocusedRef.current.isConnected) return;
    lastFocusedRef.current = null;
    primaryRef.current?.focus();
  });

  return (
    <div ref={layoutRef} className={styles.layout}>
      <header className={styles.header}>
        <h2 id={titleId} className={styles.title}>
          Summon Jarvis for macOS
        </h2>
        <RoundIconButton icon="x" label="Close" onClick={onClose} />
      </header>

      <ol className={styles.steps} aria-label="Jarvis setup steps">
        {STEPS.map(({ id, label }) => (
          <li key={id}>
            <button
              type="button"
              className={styles.step}
              aria-current={id === step ? 'step' : undefined}
              disabled={id !== 'install' && !isInstalled}
              onClick={() => onStep(id)}
            >
              {label}
            </button>
          </li>
        ))}
      </ol>

      {/* biome-ignore lint/a11y/noNoninteractiveTabindex: the arrow keys scroll it only while it has the focus */}
      <section key={step} className={styles.body} aria-label="Jarvis setup" tabIndex={0}>
        {children}
      </section>

      <footer className={styles.footer}>
        {secondary && (
          <Button variant="secondary" onClick={onClickOf(secondary)} aria-busy={secondary.isBusy}>
            {secondary.label}
          </Button>
        )}
        {primary && (
          <Button ref={primaryRef} onClick={onClickOf(primary)} aria-busy={primary.isBusy}>
            {primary.label}
          </Button>
        )}
      </footer>
    </div>
  );
}

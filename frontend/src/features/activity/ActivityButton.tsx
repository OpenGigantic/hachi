// ActivityButton: opens the activity sheet from the phone top bar. Its badge counts the
// decisions waiting on you.

import { RoundIconButton } from '../../components/ui/RoundIconButton';
import { useStore } from '../../lib/store/store';
import { needsYou } from './needsYou';

export interface ActivityButtonProps {
  open: boolean;
  onOpen: () => void;
  /** The id of the sheet this opens. */
  controls: string;
}

export function ActivityButton({ open, onOpen, controls }: ActivityButtonProps) {
  const waiting = useStore((s) => s.approvals.length);
  const label = waiting > 0 ? `Activity, ${needsYou(waiting)}` : 'Activity';

  return (
    <RoundIconButton
      icon="panel-right"
      label={label}
      badge={waiting}
      isExpanded={open}
      controls={open ? controls : undefined}
      opensDialog
      onClick={onOpen}
    />
  );
}

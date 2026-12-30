import { useStore } from '../../lib/store/store';

const FIRST_ROUTINE =
  'Every weekday at 8:00, summarize my inbox and calendar, and flag anything urgent.';

/** Put the routine that setup suggests in the message box, where you can change and send it. */
export function draftFirstRoutine(): void {
  const { composer, setComposer, showToast } = useStore.getState();
  if (composer.trim()) {
    showToast("Your message box has a draft, so the routine wasn't added", 'blocked');
    return;
  }
  setComposer(FIRST_ROUTINE);
  showToast('Your routine is in the message box. Send it to set it up', 'success');
}

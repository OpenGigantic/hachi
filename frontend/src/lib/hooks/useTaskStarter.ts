import { useNavigate } from '@tanstack/react-router';
import { useStore } from '../store/store';

export function useTaskStartBlocker(): string | null {
  const streaming = useStore((s) => s.streaming);
  // Starting a task clears the conversation draft and sends its attachments.
  const hasDraft = useStore((s) => s.pendingAttachments.length > 0 || s.composer.trim() !== '');
  return streaming
    ? 'Wait for Hachi to finish replying.'
    : hasDraft
      ? 'Send or clear your conversation draft first.'
      : null;
}

/** Start a task outside the composer without sending an unrelated draft. */
export function useTaskStarter() {
  const navigate = useNavigate();
  const startTask = useStore((s) => s.startTask);
  const reason = useTaskStartBlocker();

  function start(prompt: string) {
    if (reason || !prompt.trim()) return;
    startTask(prompt);
    navigate({ to: '/' });
  }

  return { start, reason };
}

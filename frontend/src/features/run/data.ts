import { endRun, watchTaskLive } from '../../lib/data/domains/chat';
import { getDurableRunLive } from '../../lib/data/domains/work';
import { useStore } from '../../lib/store/store';

/**
 * Show a durable run on the run screen while a turn of its conversation carries it on.
 *
 * Returns false for any other task, which has no conversation of its own to follow.
 */
export function watchDurableRun(id: number | undefined): boolean {
  const run = useStore.getState().runs.find((r) => r.id === id);
  if (!run?.sessionId) return false;
  watchTaskLive(run.sessionId, run.title);
  void endIfOver(run.id);
  return true;
}

/** End a run on the screen if it ended since the list was loaded, so its last event is past. */
async function endIfOver(id: number): Promise<void> {
  const run = await getDurableRunLive(id);
  if (run && run.status !== 'running') endRun(null, run.detail);
}

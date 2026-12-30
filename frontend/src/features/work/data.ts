import { runSchedule } from '../../lib/data/domains/scheduleRun';
import { loadWork } from '../../lib/data/domains/work';
import { useStore } from '../../lib/store/store';

/** Ask the gateway to run the routine of a failed task again, and say whether it does. */
export async function retryFailedLive(id: number): Promise<void> {
  const { failed, showToast } = useStore.getState();
  const scheduleId = failed.find((task) => task.id === id)?.scheduleId;
  const problem = scheduleId ? await runSchedule(scheduleId) : 'It has no routine to run.';
  if (problem !== null) {
    showToast(`Could not try it again. ${problem}`, 'blocked');
    return;
  }
  const { closeWork, setWorkFilter } = useStore.getState();
  closeWork();
  setWorkFilter('active');
  showToast('Retrying. Hachi is working', 'working');
  void loadWork();
}

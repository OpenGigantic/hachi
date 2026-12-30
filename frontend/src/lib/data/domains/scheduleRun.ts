import { apiSend } from '../client';
import { promptFailureMessage } from './chat_recovery';

/** Return why the gateway doesn't run a schedule now, or null if it does. */
export async function runSchedule(scheduleId: string): Promise<string | null> {
  try {
    const { ok, detail } = await apiSend<{ ok: boolean; detail?: string }>(
      'POST',
      `/schedules/${encodeURIComponent(scheduleId)}/run-now`,
    );
    return ok ? null : (detail ?? 'The gateway did not start it.');
  } catch (err: unknown) {
    return promptFailureMessage(err);
  }
}

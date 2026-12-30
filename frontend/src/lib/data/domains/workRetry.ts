import type { FailedTask } from '../types';

/** Return the routine that can run a failed job again, or why there is none. */
export function findRetry(
  job: { job_id: string; kind: string },
  schedules: { schedule_id: string }[],
): Pick<FailedTask, 'scheduleId' | 'noRetry'> {
  // The job of a routine is named "schedule:", its id, and a part that differs for each run.
  const routine = schedules.find((s) => job.job_id.startsWith(`schedule:${s.schedule_id}:`));
  if (routine) return { scheduleId: routine.schedule_id };
  if (job.kind === 'schedule') {
    return { noRetry: "This routine was deleted, so it can't run again." };
  }
  return {
    noRetry: "Hachi can't run this job again. If you still need it, ask for it in a conversation.",
  };
}

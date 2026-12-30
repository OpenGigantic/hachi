# ADR-0004: Durable agent run-state on the existing SQLite job substrate

- Status: Proposed (phase 2 design)
- Date: 2026-06-21
- Related: depends on ADR-0003

## Context

There is no durable agent run-state; a restart loses in-flight runs.
`core_suspend_workflow` is a verified no-op that lies about persistence (`tools/workflow_tools.py` `suspend_workflow`).
Meanwhile a durable `SQLiteJobQueue` + `JobRegistry` already exists but is unwired: every production job is `func=`-only and is deliberately failed on restart (`jobs/queue.py` `SQLiteJobQueue._recover_running`).
The durable Scheduler and the approval-wait registry already model "park → external resolve → wake".

## Decision

Build the agent runtime on the substrate already present rather than adopting an external engine:

- Add a `RunState` record + `RunStateStore` (a SQLite table reusing `SessionStore`'s WAL/backup/migration patterns).
- Generalize `PendingApprovalRegistry` into a durable `WaitConditionRegistry` (USER/EVENT/TIME now; WEBHOOK/TOOL as seams).
- Activate `JobRegistry` so resumes and reactive handlers run as named, restart-surviving jobs.
- Replace `core_suspend_workflow` with a real suspend (persist `RunState=WAITING` + `WaitCondition`) and turn-granular resume.
  On wake, replay the durable transcript into a fresh turn with the wait result injected (reusing session-resume, `gateway/orchestrator.py` `AgentSession.resume_from_session`), rather than reconstructing fragile mid-loop state.
  Until resume is fully wired, the tool fails openly instead of lying.

## Alternatives considered

1. External workflow engine (Temporal/Restate/Airflow).
   Rejected: a heavyweight external dependency and operational surface for a single-node single-user app; the in-house job queue + session store already provide the primitives.
   Revisit only at multi-node scale.
2. Keep `core_suspend_workflow`, add persistence later.
   Rejected: it actively misinforms the model and shipped skills depend on it; the false success report must be removed now (fail openly), not deferred.
3. Persist full conversation in `RunState.payload`.
   Rejected: the transcript is already durable in `SessionStore`; `payload` carries only minimal continuation context to avoid duplication and drift.
4. Mid-iteration resume (re-enter the loop at a saved cursor).
   Rejected by an amendment in the design review: a turn's live state is more than a cursor (history, partial tool calls, in-flight reasoning), and reconstructing it exactly is fragile and a double-execution hazard.
   Turn-granular resume (replay → fresh turn) reuses proven machinery and is idempotent.

## Consequences

Positive: in-flight runs survive restart; `wait_for_user`/`wait_for_event`/`wait_until` become real and resumable; the misleading suspend is eliminated; the dormant durable-job path is finally used (also fixing background-job loss); one shared migration helper lands (closing the tech-debt item for the missing migration framework).

Negative: a new core subsystem and a `runs` table; `func=`→`handler=` job conversion must be regression-tested; resume re-entrancy needs idempotent wakes; the single-threaded worker remains a throughput limit (documented, deferred).

Reversibility: medium.
The runtime is additive and the loop is unchanged when nothing suspends, but adoption by skills makes removal costly.

## Amendment: Process-level JobQueue for run wakes

Decided for `#276`: `POST /runs/{run_id}/wake` dispatches `"resume_run"` through a process-level `JobQueue` owned by `ProcessSharedServices` (exposed through `GatewayControlPlane.job_queue`), rather than registering a handler only on an existing session's queue.

Why: an external wake can arrive right after a gateway restart before any chat session has booted, when no session queue exists yet.
`SQLiteJobQueue` leaves handler-name rows (`handler_name="resume_run"`) unowned in `jobs.db`, so enqueuing on the process-level queue survives restarts and lets the resident worker run `handle_resume_run`.
When `GatewayControlPlane` runs standalone without a shared queue (as in isolated unit tests), it preserves the inline `resume_run` fallback.

## Amendment: A resumed turn that is cut off

Decided with BB-681: a run is `completed` only when its resumed turn finished, or suspended the task again.
After any other end (a stop, a shutdown, a limit, a failed model call, or a crash) the run is `waiting` again, and `detail` says why.
Another `POST /runs/{run_id}/wake` carries it on.

Hachi doesn't repeat the turn by itself, as it doesn't repeat a schedule's run, because the turn can have done a part of the task already.
The wake of such a run carries `retry_of`, the time of the state that the person saw, so a job that a crash left in the queue does nothing.
The model is told that an earlier attempt was cut off and that it has to check what is done.

The process that carries a run on holds a mark in `runs.db.running`, a locked file that the system unlocks when the process ends.
A `running` run without a mark was lost, and the next look at it lets it wait again.
A saved heartbeat was the alternative; it needs a thread and a time limit, and a slow turn could pass for a lost one.

## Amendment: Which process carries on a run

Decided with BB-684: a worker takes a `resume_run` job only if its process serves chats, and if no other process serves the run's conversation.
Every process on a home shares `jobs.db`, so any worker used to take any wake.

The process that serves a conversation holds a mark in `sessions.db.open`, as for a run.
If that process is gone, any other process that serves chats takes the job.
A chat of `hachi run --repl` or `hachi channel` can't carry on a run, so it doesn't keep a gateway from doing it.
That chat then doesn't know about the resumed turn until it is opened again.

## Amendment: Waits for a time

Decided with BB-685: when a run starts to wait for a time, its `resume_run` job is queued at once, with that time as `scheduled_for`.
The queue already keeps such a job over a restart, and a run that was woken or cancelled before then makes the job do nothing.
A gateway starts the wake worker at its start, because no chat may be open at that time.

The sweep of runs past `timeout_at` stays for time limits of other waits, behind `[jobs] durable_handlers`.
Setting `timeout_at` for these runs was the alternative.
The sweep needs that setting and an open chat, and it queues another job every 30 seconds until the run changes.

Waits for an `event` or a `webhook` still go on only after a wake.

Decided with BB-760: the start of a gateway queues the job of each such run that has none, because `runs.db` and `jobs.db` can't change in one transaction.
It leaves out a run with a `detail`, which only a person may repeat.

Decided with BB-762: a message in the chat doesn't end a run that waits for a time, because the message can be about something else.
The reply that suspended the task says when Hachi goes on, and the wake tells the model not to repeat what the conversation shows as done.

## Amendment: The run of a schedule

Decided with BB-721: the `payload` of such a run names its schedule and its turns, and the schedule service carries it on.
`docs/DECISIONS.md` has the reasons.

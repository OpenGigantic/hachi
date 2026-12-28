"""Recurring schedules for proactive agents.

The job queue (:mod:`hachi.jobs.queue`) already handles one-shot delayed work
with retries/backoff. This module adds the missing piece for proactive agents:
**recurring** schedules (``once`` at a time, ``every`` N seconds, or a ``cron``
expression) persisted across restarts so the agent can act without being asked.

The cron matcher is a dependency-free implementation of the common 5-field subset
(``*``, ``*/n``, ``a,b``, ``a-b``, ``a-b/n``) for minute / hour / day-of-month /
month / day-of-week. Day-of-week uses cron numbering (0 or 7 = Sunday).

Timezone handling
-----------------
Cron schedules are evaluated in the timezone specified by a schedule's ``timezone``
field: ``"local"`` for the user's clock, or ``"utc"``, the default.  ``next_run`` and
``last_run`` are always stored as UTC ISO-8601 strings; the timezone is only used
when computing the next cron match.  Interval and once schedules remain UTC-only
(they are duration-based, not "fire at 09:00 local time" semantics).

The :class:`Scheduler` is pure logic over an injected ``now``, so it is fully
testable without a clock, network, or running agent. Execution/delivery is wired
in by passing a ``fire`` callback to :meth:`Scheduler.tick`.

Runs
----
The ``fire`` callback does the task, hands the reply to :func:`deliver_result`, and returns
a :class:`RunResult`. ``gateway/schedule_runs.py`` has the one that the gateway uses. The
scheduler keeps the results of a schedule's last runs (:meth:`Scheduler.runs`).

A run is claimed in the file before it starts, in a way that every process sees. If its
process dies, the run is recorded as interrupted and isn't repeated.

Missed-run semantics
--------------------
When the tick loop wakes up late (process slept, system suspended) and a schedule
is overdue by N occurrences, **exactly one catch-up run fires**; missed occurrences
are dropped.  This is the ``collapse-to-one`` strategy.  The choice is logged at
INFO level so operators can tell that N-1 occurrences were silently skipped.

Tick serialization
------------------
Each due schedule is run by the ``fire`` callback **synchronously** inside
:meth:`Scheduler.tick`.  The tick method does not spawn background threads; the
caller (:class:`ScheduleRunner`) runs inside a dedicated daemon thread.  A slow
``fire`` callback will delay subsequent schedules within the *same* tick but will
NOT delay the *next* tick (because :class:`ScheduleRunner` measures wall-clock
time from the *end* of each tick).

The serialization guarantee: schedules within one tick are executed sequentially,
one-at-a-time. A schedule that runs already, in this process or another, is skipped.
"""

from hachi.jobs.scheduler._cron import cron_matches, cron_next
from hachi.jobs.scheduler._delivery import deliver_result
from hachi.jobs.scheduler._runs import (
    RunNotStartedError,
    RunOutcome,
    RunResult,
    ScheduleRun,
)
from hachi.jobs.scheduler._schedule import Schedule, ScheduleKind
from hachi.jobs.scheduler._schedule import _parse_dt as parse_schedule_time
from hachi.jobs.scheduler._scheduler import Scheduler, ScheduleRunner
from hachi.jobs.scheduler._store import ScheduleStore

__all__ = [
    "RunNotStartedError",
    "RunOutcome",
    "RunResult",
    "Schedule",
    "ScheduleKind",
    "ScheduleRun",
    "ScheduleRunner",
    "ScheduleStore",
    "Scheduler",
    "cron_matches",
    "cron_next",
    "deliver_result",
    "parse_schedule_time",
]

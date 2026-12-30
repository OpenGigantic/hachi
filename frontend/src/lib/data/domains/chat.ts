// ============================================================
// Hachi web app: chat / sessions / streaming domain
// Wires: POST /sessions (lazy, once), POST /sessions/{id}/messages,
//        GET /sessions/{id}/stream (SSE), GET /sessions?limit=10
//
// Circular-import strategy:
//   store.ts → (dynamic import) → chat.ts → useStore
//   store.ts live-mode branches call chat.ts functions via dynamic import().
//   chat.ts imports useStore directly for reading/writing state (no cycle
//   because store.ts never statically imports chat.ts).
// ============================================================

import {
  allowAlways,
  approve,
  decline,
  leashFromEvent,
  loadApprovals,
} from '../../../features/approvals/data';
import { ensureNotificationPermission, notifyApprovalPending } from '../../notifications';
import { useStore } from '../../store/store';
import { ApiError, apiGet, apiSend, isNetworkError, USE_MOCKS } from '../client';
import { registerLoader } from '../live';
import type { components } from '../schema';
import type { ChatMessage, InContextLeash, Session } from '../types';
import * as budgetNotice from './budget_notice';
import { Conversation } from './chatConversation';
import type { History } from './chatHistory';
import * as recovery from './chat_recovery';
import * as transcript from './chatTranscript';
import { bindTurn, keepTurns, type TurnSend } from './chatTurns';
import { extractInjectedAttachments } from './injectedAttachments';
import { addRunText, RUN_LINES_MAX, TEXT_EVENT, textOfEvents } from './runText';
import { loadDailySpend } from './spend';

export { reconstructMessagesFromEvents } from './chatHistory';
export { extractInjectedAttachments };

// ============================================================
// 1. Module-level session id, persisted to sessionStorage
//    Reusing across same-tab refreshes reconnects to the same session.
// ============================================================

const SESSION_STORAGE_KEY = 'hachi.liveSessionId';

function persistSessionId(id: string | null): void {
  try {
    if (id) {
      sessionStorage.setItem(SESSION_STORAGE_KEY, id);
    } else {
      sessionStorage.removeItem(SESSION_STORAGE_KEY);
    }
  } catch {
    // private browsing / storage disabled: ignore
  }
}

function readPersistedSessionId(): string | null {
  try {
    return sessionStorage.getItem(SESSION_STORAGE_KEY) ?? null;
  } catch {
    return null;
  }
}

// ── Per-page-load nonce (BB-12) ───────────────────────────────────────────────
// store.ts's _id counter resets to 100 on every page load. The gateway session
// UUID is preserved across refreshes (sessionStorage), so `turn-102` from a
// prior load would match the idempotency cache and replay the old response
// instantly. A nonce generated at module-load time breaks that collision while
// preserving retry behavior (retryLastMessage reuses the same hachiMsgId and
// therefore the same nonce+id pair → same key → cache hit, as intended).
const _PAGE_NONCE: string =
  typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID().slice(0, 8)
    : Math.random().toString(36).slice(2, 10);

/** Build the per-turn idempotency key. Exported for unit testing only. */
export function buildTurnKey(nonce: string, hachiMsgId: number): string {
  return `turn-${nonce}-${hachiMsgId}`;
}

// ── Run-slice text coalescing ─────────────────────────────────────────────────
// We coalesce consecutive text.stream.delta events into a single trailing line
// rather than pushing one line per token.  _textLineActive is true while the
// last runLines entry is an in-progress text delta; when a non-text event
// arrives we clear the flag so the next text event opens a fresh line.
let _textLineActive = false;

// ── Cost baseline tracking ────────────────────────────────────────────────────
// The gateway's `usage.updated` payload carries a CUMULATIVE `estimated_cost_usd`
// (running total since session boot, from the gateway orchestrator's cost
// snapshot and CostTracker.snapshot() in core/llm/_cost.py, which accumulates via +=).
//
// To derive the cost delta for *this turn* we snapshot two baselines at stream
// start:
//   _costCumAtTurnStart:  the last cumulative value seen before this turn's
//                         first `usage.updated` event. Starts at 0 for the
//                         first turn; carries forward across transcript.
//   _spentAtTurnStart:    the `spent` field in the store at the moment we
//                         open the SSE stream, so we can reconstruct the
//                         absolute `spent` as turns accumulate.
//
// On each `usage.updated` tick:
//   turnDelta = cumulative - _costCumAtTurnStart
//   taskSpent = turnDelta           (cost of THIS turn only)
//   spent     = _spentAtTurnStart + turnDelta  (all-time total)
//
// Example: gateway sends 0.01, 0.02, 0.03 over 3 ticks of a turn where
// _costCumAtTurnStart = 0 and _spentAtTurnStart = 0.05 (prior turns).
//   tick1: taskSpent=0.01, spent=0.06
//   tick2: taskSpent=0.02, spent=0.07
//   tick3: taskSpent=0.03, spent=0.08  ← correct; no double-count.
let _costCumAtTurnStart = 0;
let _spentAtTurnStart: number | undefined;
// Updated on every usage.updated tick so we always know the last cumulative
// value; used to seed _costCumAtTurnStart when the next turn opens.
let _lastKnownCumCost = 0;

// ============================================================
// 2. Raw gateway shapes
// ============================================================

// GET /sessions returns an array directly (per control_plane.recent_sessions)
// which returns list[dict] from session_store.get_recent_sessions:
//   { id, started_at, ended_at, model, total_turns, title,
//     total_tokens, total_cost_usd }
interface GatewaySession {
  id?: string;
  started_at?: string;
  ended_at?: string | null;
  model?: string | null;
  total_turns?: number | null;
  title?: string | null;
  total_tokens?: number | null;
  total_cost_usd?: number | null;
}

// ============================================================
// 3. Adapters
// ============================================================

function adaptSession(raw: GatewaySession, idx: number): Session {
  // "active" = ended_at is null/missing (open session)
  const active = !raw.ended_at;
  // Format date from ISO string
  let date = 'unknown';
  if (raw.started_at) {
    try {
      date = new Date(raw.started_at).toLocaleDateString('en-GB', {
        day: 'numeric',
        month: 'short',
        year: 'numeric',
      });
    } catch {
      date = raw.started_at;
    }
  }
  return {
    // Use the string id directly; Session.id is typed as string
    id: raw.id ?? String(idx),
    title: raw.title ?? 'Unnamed session',
    turns: raw.total_turns ?? 0,
    model: raw.model ?? 'unknown',
    date,
    active,
  };
}

// ============================================================
// 4. The open conversation
// ============================================================

let _conversation = openConversation(readPersistedSessionId());
// A new tab continues the newest open conversation, until the person chooses one.
let _hasChosen = _conversation.id !== null;
let _isPageOpen = false;
/** The keys of the messages whose requests are under way. */
const _requests = new Set<string>();

function openConversation(id: string | null): Conversation {
  return new Conversation(id, {
    onHistory: handleHistory,
    onHistoryMissing: () => {
      // Without the history, new messages still show up below this one.
      const text = '(session resumed, history unavailable)';
      const { messages } = useStore.getState();
      if (messages.length > 0) return;
      showMessages([{ id: Date.now(), role: 'hachi', text, cards: [], routine: null }]);
    },
    onEvents: handleEvents,
    onOpen: () => useStore.getState().setReconnecting(false),
    onLost: () => {
      const store = useStore.getState();
      store.setReconnecting(true);
      showMessages(transcript.loseTurns(store.messages, recovery.GATEWAY_UNREACHABLE, _requests));
    },
    isWaiting: () => useStore.getState().messages.some(transcript.isUnfinished),
  });
}

/** Leave the open conversation for another one, whose messages come later. */
function changeConversation(id: string | null): void {
  keepListed();
  _conversation.close();
  _conversation = openConversation(id);
  _conversation.setWatched(isWatched());
  _hasChosen = true;
  persistSessionId(id);
  _textLineActive = false;
  _lastKnownCumCost = 0;
  _costCumAtTurnStart = 0;
  _spentAtTurnStart = undefined;
}

function isWatched(): boolean {
  return _isPageOpen && document.visibilityState === 'visible';
}

document.addEventListener('visibilitychange', () => _conversation.setWatched(isWatched()));

/** Show these messages, and whether Hachi works on one of them, with *run* in the same update. */
function showMessages(messages: ChatMessage[], run: ReturnType<typeof takeRunText> = {}): void {
  const store = useStore.getState();
  const isSame =
    messages.length === store.messages.length && messages.every((m, i) => m === store.messages[i]);
  store.hydrate({
    streaming: messages.some(transcript.isWorking),
    ...run,
    ...(isSame ? {} : { messages }),
  });
}

// ============================================================
// 5. Approval requests
// ============================================================

/** Show the oldest request that waits, in the chat and on the run screen. */
function showRequests(requests: InContextLeash[]): void {
  _conversation.requests = requests;
  const next = requests[0] ?? null;
  const store = useStore.getState();
  store.hydrate({ inContext: next });
  if (next && store.dataMode === 'live') {
    const { request, action, why } = next;
    store.hydrate({ runLeash: { request, action, why }, runStreaming: false });
    _textLineActive = false;
  }
}

/** Return the requests that wait after an event, which can bring, answer, or end them. */
function requestsAfter(requests: InContextLeash[], event: transcript.TurnEvent): InContextLeash[] {
  switch (event.event_type) {
    case 'permission.requested': {
      const { messages } = useStore.getState();
      const reply = messages.find((m) => m.replyTurn?.id === event.turn_id) ?? messages.at(-1);
      const leash = leashFromEvent(event.payload ?? {}, reply?.id ?? 0);
      const isNew = leash && !requests.some((r) => r.approvalId === leash.approvalId);
      return isNew ? [...requests, leash] : requests;
    }
    case 'permission.decided': {
      const decided = leashFromEvent(event.payload ?? {}, 0)?.approvalId;
      return requests.filter((r) => r.approvalId !== decided);
    }
    case 'session.chat.completed':
    case 'session.chat.failed':
      return [];
    default:
      return requests;
  }
}

// ============================================================
// 6. SSE event handler: run-slice driver
// ============================================================

/** Return the change to the run screen that the text of these events makes, if they have any. */
function takeRunText(events: transcript.TurnEvent[]) {
  const text = textOfEvents(events);
  if (!text) return {};
  const runLines = addRunText(useStore.getState().runLines, text, _textLineActive);
  _textLineActive = true;
  return { runLines };
}

/**
 * Update the run slice from a single SSE event.
 * Only called in live mode (guarded by caller).
 */
function driveRunSlice(eventType: string, payload: Record<string, unknown>): void {
  const store = useStore.getState();

  switch (eventType) {
    case TEXT_EVENT:
      store.hydrate(takeRunText([{ payload }]));
      break;

    case 'thinking.step': {
      _textLineActive = false;
      const prev = store.runLines;
      if (prev.length > 0 && prev[prev.length - 1].text === '· thinking…') break;
      const next = [...prev, { text: '· thinking…', tone: 'muted' }];
      store.hydrate({ runLines: next.length > RUN_LINES_MAX ? next.slice(-RUN_LINES_MAX) : next });
      break;
    }

    case 'tool.call.started': {
      _textLineActive = false;
      const name = typeof payload.name === 'string' ? payload.name : 'tool';
      const next = [...store.runLines, { text: '▸ ' + name, tone: 'muted' }];
      store.hydrate({ runLines: next.length > RUN_LINES_MAX ? next.slice(-RUN_LINES_MAX) : next });
      break;
    }

    case 'tool.call.completed': {
      _textLineActive = false;
      const name = typeof payload.name === 'string' ? payload.name : 'tool';
      const next = [...store.runLines, { text: '✓ ' + name, tone: 'success' }];
      store.hydrate({ runLines: next.length > RUN_LINES_MAX ? next.slice(-RUN_LINES_MAX) : next });
      break;
    }

    case 'subagent.started': {
      _textLineActive = false;
      const role = typeof payload.role === 'string' ? payload.role : 'agent';
      const task = typeof payload.task === 'string' ? payload.task : '';
      const memberId = role + ':' + task.slice(0, 24);
      // Deduplicate by id
      const existing = store.runPack.find((p) => p.id === memberId);
      const newPack = existing
        ? store.runPack
        : [
            ...store.runPack,
            {
              id: memberId,
              name: role,
              role,
              task,
              status: 'working' as const,
              tokens: 0,
            },
          ];
      const nextLines = [
        ...store.runLines,
        { text: '→ delegated to ' + role + ': ' + task, tone: 'muted' },
      ];
      store.hydrate({
        runPack: newPack,
        runLines: nextLines.length > RUN_LINES_MAX ? nextLines.slice(-RUN_LINES_MAX) : nextLines,
      });
      break;
    }

    case 'subagent.completed': {
      _textLineActive = false;
      const role = typeof payload.role === 'string' ? payload.role : 'agent';
      const status = typeof payload.status === 'string' ? payload.status : 'done';
      const tone = status === 'error' || status === 'failed' ? 'danger' : 'success';
      const updatedPack = store.runPack.map((p) =>
        p.role === role || p.id.startsWith(role + ':') ? { ...p, status: 'done' as const } : p,
      );
      const nextLines = [...store.runLines, { text: '✓ ' + role + ' ' + status, tone }];
      store.hydrate({
        runPack: updatedPack,
        runLines: nextLines.length > RUN_LINES_MAX ? nextLines.slice(-RUN_LINES_MAX) : nextLines,
      });
      break;
    }

    case 'session.chat.completed': {
      if (store.runDone) break; // The answer to the request said it, or the person stopped it.
      _textLineActive = false;
      const ending = transcript.withNotice('', payload.notice);
      const doneLines = [
        ...store.runLines,
        ending ? { text: ending, tone: 'danger' } : { text: '✓ done', tone: 'success' },
      ];
      const donePack = store.runPack.map((p) => ({ ...p, status: 'done' as const }));
      store.hydrate({
        runDone: true,
        runStreaming: false,
        runLines: doneLines.length > RUN_LINES_MAX ? doneLines.slice(-RUN_LINES_MAX) : doneLines,
        runPack: donePack,
      });
      if (!ending) clearRunSoon();
      break;
    }

    default:
      break;
  }
}

// ============================================================
// 7. Events of the open conversation
// ============================================================

/** Show what was said before, and the request that a running turn waits with. */
function handleHistory({ events }: History): void {
  showMessages(keepTurns(transcript.replayHistory(useStore.getState().messages, events)));
  const requests = events.reduce(requestsAfter, _conversation.requests);
  if (requests !== _conversation.requests) showRequests(requests);
}

function handleEvents(events: transcript.TurnEvent[]): void {
  const messages = transcript.applyTurnEvents(useStore.getState().messages, events);
  // Text alone comes in each frame, so the chat and the run screen take it in one update.
  const isText = events.every((event) => event.event_type === TEXT_EVENT);
  const runText = isText ? events.filter((event) => isOfRun(event, messages)) : [];
  showMessages(messages, takeRunText(runText));
  for (const event of events) {
    budgetNotice.rememberBudgetNotice(event);
    handleEvent(event);
    if (!isText && isOfRun(event)) driveRunSlice(event.event_type ?? '', event.payload ?? {});
  }
}

/** Do what an event means for the rest of the app. Its message is up to date already. */
function handleEvent(event: transcript.TurnEvent): void {
  const payload = event.payload ?? {};
  rememberSavedId(payload.session_id);
  const requests = requestsAfter(_conversation.requests, event);
  if (requests !== _conversation.requests) showRequests(requests);

  switch (event.event_type) {
    case 'permission.requested':
      // M10: notify the user if they've switched to another tab
      notifyApprovalPending(leashFromEvent(payload, 0)?.request ?? '');
      // The Leash screen shows the request too. The gateway lists it before it sends the event.
      void loadApprovals();
      break;
    case 'permission.decided':
      void loadApprovals();
      break;
    case 'usage.updated':
      showUsage(payload);
      break;
    case 'session.chat.completed':
      showModel(payload);
      refreshAfterTurn(event.turn_id ?? null);
      break;
    case 'session.chat.failed':
      refreshAfterTurn(event.turn_id ?? null);
      break;
    default:
      break;
  }
}

/** Remember the id that the conversation is saved under, by which the list names it. */
function rememberSavedId(id: unknown): void {
  if (typeof id !== 'string' || !id || id === _conversation.savedId) return;
  _conversation.savedId = id;
  persistSessionId(id);
}

/** Show the model that answered, which the event may leave out. */
function showModel({ model }: Record<string, unknown>): void {
  if (typeof model === 'string' && model) useStore.getState().hydrate({ lastUsedModel: model });
}

function showUsage(payload: Record<string, unknown>): void {
  // estimated_cost_usd is CUMULATIVE (session running total, not a delta).
  // We convert to a per-turn delta using baselines captured when the message is sent.
  const cumCost =
    typeof payload.estimated_cost_usd === 'number' ? payload.estimated_cost_usd : null;
  const store = useStore.getState();
  if (cumCost != null) {
    _lastKnownCumCost = cumCost;
    const turnDelta = Math.max(0, cumCost - _costCumAtTurnStart);
    store.hydrate({
      taskSpent: Math.round(turnDelta * 1000) / 1000,
      // Without the day's total, one turn's cost would pass for today's spend (BB-349).
      ...(_spentAtTurnStart === undefined
        ? {}
        : { spent: Math.round((_spentAtTurnStart + turnDelta) * 1000) / 1000 }),
      ...(store.dataMode === 'live' ? { runSpent: Math.round(turnDelta * 1000) / 1000 } : {}),
    });
  }
  showModel(payload);
}

let _refreshedTurn: string | null = null;
let _titleTimer: ReturnType<typeof setTimeout> | undefined;

/** Load what a finished turn changes: today's spend, and the list with its titles. */
function refreshAfterTurn(turnId: string | null): void {
  _conversation.rest();
  if (turnId && turnId === _refreshedTurn) return; // Both the stream and the request say it.
  _refreshedTurn = turnId;
  void loadDailySpend();
  void loadSessions();
  // The gateway writes a title after the turn, so look again shortly.
  clearTimeout(_titleTimer);
  _titleTimer = setTimeout(() => void loadSessions(), 2500);
}

// ============================================================
// 7a. The run screen, which shows the last task from this page
// ============================================================

/** The key of the message whose run the run screen shows, or null for a turn without one. */
let _runKey: string | null = null;

function isOfRun(
  { turn_id: turnId }: transcript.TurnEvent,
  messages = useStore.getState().messages,
): boolean {
  if (useStore.getState().dataMode !== 'live') return false;
  return (
    !turnId || messages.some((m) => m.replyTurn?.id === turnId && m.replyTurn.requestId === _runKey)
  );
}

function beginRun(text: string, requestId: string | null): void {
  _runKey = requestId;
  _textLineActive = false;
  const store = useStore.getState();
  _costCumAtTurnStart = _lastKnownCumCost;
  _spentAtTurnStart = store.spent;
  if (store.dataMode !== 'live') return;
  // Also clears runLines/runPack so the previous turn's entries don't persist.
  store.hydrate({
    runView: {
      id: Date.now(),
      title: text.slice(0, 60) || 'Live run',
      status: 'working',
      progress: 0,
      spent: 0,
      budget: store.taskCap,
    },
    runLines: [{ text: 'hachi ▸ working on your task', tone: 'muted' }],
    runPack: [],
    runSteps: [],
    runDone: false,
    runLeash: null,
    runStreaming: true,
    runSpent: 0,
  });
}

/** Show a task that goes on without a message on the run screen, and open its conversation. */
export function watchTaskLive(sessionId: string, title: string): void {
  if (!_conversation.followIfKnownAs(sessionId)) void switchSessionLive(sessionId);
  beginRun(title, null);
}

/** Clear the finished run after a moment, unless another one has started. */
function clearRunSoon(): void {
  const key = _runKey;
  setTimeout(() => {
    if (_runKey === key) useStore.getState().hydrate({ runLines: [], runPack: [] });
  }, 2000);
}

/** End the run of a message whose request is answered, if no event has done so. */
export function endRun(requestId: string | null, notice?: string | null): void {
  if (requestId === _runKey) driveRunSlice('session.chat.completed', { notice });
}

// ============================================================
// 8. Live action: send a message
// ============================================================

interface Outgoing {
  text: string;
  /** The reply that shows the answer. */
  replyId: number;
  requestId: string;
  attachmentIds: string[];
  turn: TurnSend;
}

/**
 * Live-mode implementation of startTask / sendMessage.
 *
 * The caller (store.ts) has already appended the "you" message and the "hachi" message
 * *hachiMsgId*. The events fill that reply. The answer to the request is its final text.
 */
export async function startTaskLive(
  text: string,
  hachiMsgId: number,
  attachmentIds: string[] = [],
  turn: TurnSend = {},
): Promise<void> {
  // M10: lazily request notification permission on first task (fire-and-forget)
  void ensureNotificationPermission();
  _hasChosen = true;
  const { messages } = useStore.getState();
  // A message that is sent again keeps its key, so the gateway doesn't run the turn twice.
  const requestId =
    messages.find((m) => m.id === hachiMsgId)?.replyTurn?.requestId ??
    buildTurnKey(_PAGE_NONCE, hachiMsgId);
  showMessages(transcript.awaitTurn(messages, hachiMsgId, requestId, attachmentIds));
  beginRun(text, requestId);
  await deliver({ text, replyId: hachiMsgId, requestId, attachmentIds, turn }, true);
}

/** Send a message in the open conversation, and show the answer in its reply. */
async function deliver(message: Outgoing, mayResend: boolean): Promise<void> {
  const from = _conversation;
  const { requestId } = message;
  _requests.add(requestId);
  try {
    const answer = await post(from, message);
    if (!answer) return;
    showMessages(transcript.answerTurn(useStore.getState().messages, requestId, answer));
    if (from === _conversation && from.id) {
      bindTurn(message.replyId, message.text, from.id, answer.turn_id);
    }
    endRun(requestId, answer.notice);
    finishRequest(from, answer.turn_id ?? null);
  } catch (err: unknown) {
    const isGone = isSessionGone(err);
    const isOpen = from === _conversation;
    if (isGone && isOpen) dropSession(from);
    if (message.turn.onFailure?.(err, isGone)) {
      endRun(requestId, recovery.promptFailureMessage(err));
      return;
    }
    if (isGone) {
      await replaceSession(message, isOpen, mayResend && isSessionExpired(err));
      return;
    }
    failRequest(requestId, err);
    finishRequest(from, null);
  } finally {
    _requests.delete(requestId);
  }
}

/** Return the gateway's answer, or null if the person stopped the task before it was sent. */
async function post(from: Conversation, message: Outgoing): Promise<transcript.TurnAnswer | null> {
  const sessionId = await from.start();
  if (from === _conversation) persistSessionId(from.savedId ?? sessionId);
  const { messages } = useStore.getState();
  const reply = messages.find((m) => m.replyTurn?.requestId === message.requestId);
  if (reply?.replyTurn?.state === 'stopping') {
    return { notice: 'The task was stopped before it started.' };
  }
  const answer = apiSend<components['schemas']['SessionMessageResponse']>(
    'POST',
    `/sessions/${sessionId}/messages`,
    {
      prompt: message.text,
      attachment_ids: message.attachmentIds,
      idempotency_key: message.requestId,
      rewind_to_turn_id: message.turn.rewindTo,
    },
  );
  from.follow();
  return answer;
}

/**
 * Load what a turn changed in a conversation that was left, whose events nobody reads.
 *
 * The open conversation does that with the event that ends the turn.
 */
function finishRequest(from: Conversation, turnId: string | null): void {
  if (from === _conversation) return;
  _unlisted = _unlisted.filter((session) => !from.isKnownAs(session.id));
  refreshAfterTurn(turnId);
}

/** Say in the reply and on the run screen why its message wasn't answered. */
function failRequest(requestId: string, err: unknown): void {
  const reason = recovery.promptFailureMessage(err);
  const isLost = isNetworkError(err);
  const store = useStore.getState();
  store.setReconnecting(isLost);
  showMessages(transcript.failTurn(store.messages, requestId, reason, isLost));
  if (!isWatched()) store.showToast(reason, 'blocked'); // The reply can't be seen.
  endRun(requestId, reason);
}

function isSessionExpired(err: unknown): boolean {
  return (
    err instanceof ApiError && (err.code === 'session_expired' || err.message === 'session_expired')
  );
}

function isSessionGone(err: unknown): boolean {
  if (!(err instanceof ApiError)) return false;
  return (
    isSessionExpired(err) ||
    err.code === 'unknown_session' ||
    err.message.toLowerCase().includes('unknown session')
  );
}

/** Let go of the open session, which the gateway doesn't have anymore, and of its turns. */
function dropSession(gone: Conversation): void {
  gone.id = null;
  changeConversation(null);
  const { messages, sessions, hydrate } = useStore.getState();
  hydrate({
    messages: messages.map((m) => (m.rewindTo ? { ...m, rewindTo: undefined } : m)),
    sessions: sessions.map((s) => ({ ...s, active: false })),
  });
}

/**
 * Go on in a new session, in place of one that the gateway doesn't have anymore.
 *
 * With *resends*, the message is sent there too, so the person doesn't have to. It gets
 * another key, because the old one belongs to the old session.
 */
async function replaceSession(message: Outgoing, isOpen: boolean, resends: boolean): Promise<void> {
  const reason = recovery.resetSessionText(resends);
  const { messages, showToast } = useStore.getState();
  if (!isOpen || !resends) {
    showMessages(transcript.failTurn(messages, message.requestId, reason, false));
    if (isOpen) showToast(reason, 'info');
    endRun(message.requestId, reason);
    return;
  }
  showToast('Session refreshed. Resending your message…', 'info');
  const requestId = `${message.requestId}-r`;
  if (_runKey === message.requestId) _runKey = requestId;
  showMessages(transcript.resendTurn(messages, message.requestId, requestId, reason));
  await deliver({ ...message, requestId, turn: {} }, false);
}

// ============================================================
// 9. Live action: stop
// ============================================================

/** Live-mode implementation of stopStreaming. The events still say how the turn ended. */
export function stopStreamingLive(): void {
  showMessages(transcript.stopTurns(useStore.getState().messages));
  showRequests([]);
  if (_conversation.id) void requestStop(_conversation.id);
}

/** Ask the gateway to stop the turn that runs, and say so if it can't. */
async function requestStop(sessionId: string): Promise<void> {
  const fail = (reason: string) =>
    useStore.getState().showToast(`Could not stop the task. ${reason}`, 'blocked');
  try {
    const { interrupted } = await apiSend<components['schemas']['SessionInterruptResponse']>(
      'POST',
      `/sessions/${sessionId}/interrupt`,
    );
    if (!interrupted) fail("The gateway doesn't run this conversation anymore.");
  } catch (err: unknown) {
    fail(recovery.promptFailureMessage(err));
    showMessages(transcript.continueTurns(useStore.getState().messages));
  }
}

/**
 * Say that the conversation page is closed. The stream closes once nothing is waited for,
 * and the turns go on.
 */
export function leaveConversationPageLive(): void {
  _isPageOpen = false;
  _conversation.setWatched(false);
}

// ============================================================
// 9a. Live action: icAllow / icDeny
// ============================================================

// Longer than a double click takes.
const NEXT_REQUEST_DELAY_MS = 400;
let _nextRequestFrom = 0;

/**
 * Take the request that the chat shows off the screen, and return it.
 *
 * The next one takes its place at once, so the second click of a double click would answer
 * a request that nobody has read. That click gets null.
 */
function takeRequest(): InContextLeash | null {
  const { inContext } = useStore.getState();
  if (!inContext) return null;
  if (Date.now() < _nextRequestFrom) {
    showRequests(_conversation.requests);
    return null;
  }
  const rest = _conversation.requests.filter((r) => r.approvalId !== inContext.approvalId);
  if (rest.length > 0) _nextRequestFrom = Date.now() + NEXT_REQUEST_DELAY_MS;
  showRequests(rest);
  return inContext;
}

export async function allowLeashLive(always = false): Promise<void> {
  const request = takeRequest();
  // Errors are soft: the request stays on the Leash screen, and the turn waits for it.
  if (request?.approvalId !== undefined) {
    await (always ? allowAlways : approve)(request.approvalId);
  }
}

export async function denyLeashLive(): Promise<void> {
  const request = takeRequest();
  if (!request) return;
  if (request.approvalId !== undefined) await decline(request.approvalId);
  stopStreamingLive(); // The person declined, so the task ends.
}

// ============================================================
// 10. Live action: open a conversation
// ============================================================

/**
 * Show the open conversation on its page: what was said before, and what comes.
 *
 * In a new tab, that is the newest conversation that isn't closed.
 */
export async function loadConversationHistory(): Promise<void> {
  if (USE_MOCKS) return; // keep seeded fixtures
  _isPageOpen = true;
  const newest = useStore.getState().sessions.find((s) => s.active);
  if (!_hasChosen && newest) changeConversation(newest.id);
  _conversation.setWatched(isWatched());
  await _conversation.readHistory();
}

/** Switch to a conversation from the list, by its saved id or its gateway id. */
export async function switchSessionLive(sessionId: string): Promise<void> {
  changeConversation(sessionId);
  const { hydrate, sessions } = useStore.getState();
  hydrate({
    messages: [],
    streaming: false,
    inContext: null,
    sessions: sessions.map((s) => ({ ...s, active: s.id === sessionId })),
  });
  await _conversation.readHistory();
}

/** Return the id that messages go to, a gateway id or a saved one, or null before the first. */
export function readLiveSessionId(): string | null {
  return _conversation.id;
}

/** The session this tab sends to, by its gateway id or its saved one, or null before its first send. */
export const getLiveSessionId = (): string | null => _conversation.id;

/** Start a new conversation. The gateway hears of it with the first message. */
export function newSessionLive(): void {
  changeConversation(null);
  const { hydrate, sessions } = useStore.getState();
  hydrate({
    messages: [],
    streaming: false,
    inContext: null,
    sessions: sessions.map((s) => ({ ...s, active: false })),
  });
}

// ============================================================
// 11a. Cleanup: POST /sessions/cleanup-empty (FIX 3)
//     Asks the backend to remove 0-message sessions, then refreshes the list.
// ============================================================

export async function cleanupEmptySessionsLive(): Promise<void> {
  if (USE_MOCKS) return;
  try {
    await apiSend<unknown>('POST', '/sessions/cleanup-empty');
  } catch {
    // Best-effort: even if the route doesn't exist yet, refresh the list.
  }
  await loadSessions();
}

// ============================================================
// 11. Loader: GET /sessions?limit=10 → UI Session[]
// ============================================================

/**
 * Conversations whose first turn still runs. The gateway lists a conversation once a turn
 * is saved, and until then the person needs a way back to it.
 */
let _unlisted: Session[] = [];

/** Keep the open conversation in the list if it is about to be left during its first turn. */
function keepListed(): void {
  const { messages, sessions, hydrate } = useStore.getState();
  const { id, savedId } = _conversation;
  const isListed = sessions.some((s) => _conversation.isKnownAs(s.id));
  if (!id || isListed || !messages.some(transcript.isUnfinished)) return;
  const question = messages.find((m) => m.role === 'you')?.text ?? '';
  const entry: Session = {
    id: savedId ?? id,
    title: question.slice(0, 60) || 'New conversation',
    turns: 1,
    model: 'unknown',
    date: 'now',
    active: false,
  };
  _unlisted = [entry, ..._unlisted];
  hydrate({ sessions: [entry, ...sessions] });
}

export async function loadSessions(): Promise<void> {
  if (USE_MOCKS) return; // keep seeded fixtures
  try {
    const raw = await apiGet<GatewaySession[]>('/sessions', { limit: 10 });
    const listed = (Array.isArray(raw) ? raw : []).map(adaptSession);
    _unlisted = _unlisted.filter(({ id }) => !listed.some((s) => s.id === id));
    const all = [..._unlisted, ...listed];
    const open = _hasChosen
      ? all.find((s) => _conversation.isKnownAs(s.id))
      : listed.find((s) => s.active);
    // NOTE: today's spend (`spent`) comes ONLY from the durable backend
    // ledger, hydrated via loadDailySpend() (GET /spend/daily).
    // We deliberately do NOT also sum session costs here; that produced a
    // second, diverging value for the same number (the inconsistency users saw).
    useStore.getState().hydrate({ sessions: all.map((s) => ({ ...s, active: s === open })) });
    useStore.getState().setLoaded('sessions');
    useStore.getState().setReconnecting(false);
  } catch {
    // Do NOT wipe the list on a transient error: a stale list beats an empty
    // one. Wiping to [] on any blip is what made the previous-sessions list flicker
    // between visible and empty. Just flag reconnecting and keep what we have.
    useStore.getState().setReconnecting(true);
  }
}

// Self-register so bootstrapLiveData() picks this up on app mount.
registerLoader('chat', loadSessions);

// ============================================================
// 12. Load a past session's transcript from GET /sessions/{id}/messages
//     Returns the reconstructed ChatMessage[] for display-only mode.
//     HTTP 404 resolves to null (unknown session id).
// ============================================================

interface GatewaySessionMessagesResponse {
  session_id?: string;
  messages?: Array<{ role: string; content: string; [key: string]: unknown }>;
}

/**
 * Fetch a past session's transcript from `GET /sessions/{id}/messages`
 * and adapt it into the same ChatMessage[] shape that loadConversationHistory
 * produces via reconstructMessagesFromEvents.
 *
 * Returns null on 404 (unknown session) so the caller can fall back gracefully.
 * Other errors propagate (the caller should handle them).
 */
export async function loadSessionMessages(
  sessionId: string,
): Promise<import('../types').ChatMessage[] | null> {
  if (USE_MOCKS) return null;

  let raw: GatewaySessionMessagesResponse;
  try {
    raw = await apiGet<GatewaySessionMessagesResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/messages`,
    );
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) return null;
    throw err;
  }

  const msgs = Array.isArray(raw.messages) ? raw.messages : [];
  if (msgs.length === 0) return [];

  // Build a minimal ChatMessage[] from role/content pairs.
  // Each user message is paired with the following assistant message.
  const result: import('../types').ChatMessage[] = [];
  let baseId = Date.now();
  for (const m of msgs) {
    const role = m.role === 'user' ? ('you' as const) : ('hachi' as const);
    const rawText = typeof m.content === 'string' ? m.content : '';
    if (role === 'you') {
      const { text, attachments: injected } = extractInjectedAttachments(rawText);
      result.push({
        id: baseId++,
        role,
        text,
        cards: [],
        routine: null,
        ...(injected.length > 0
          ? { attachments: injected.map((a) => ({ name: a.name, mediaType: '', size: 0 })) }
          : {}),
      });
    } else {
      result.push({ id: baseId++, role, text: rawText, cards: [], routine: null });
    }
  }
  return result;
}

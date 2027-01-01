// Which message each event of a conversation belongs to.
//
// Every live event names its turn, and so does saved history. A message sent from this tab is
// bound to its turn by the key it was sent with, or by the answer to its request. A turn that
// no message is bound to came from elsewhere: another tab, a channel, or a schedule.
// Everything here is a pure function from messages to messages.

import type { ActionCard, ChatMessage, ReplyTurn, TurnOutcome } from '../types';
import { BUDGET_UNENFORCED, budgetNoticeCards } from './budget_notice';
import { extractInjectedAttachments } from './injectedAttachments';

/** One event, from the stream or from the history. */
export interface TurnEvent {
  sequence?: number;
  event_type?: string;
  payload?: Record<string, unknown>;
  time?: string;
  turn_id?: string | null;
}

/** What the gateway answers to the request that sent a message. */
export interface TurnAnswer {
  turn_id?: string | null;
  response?: string;
  outcome?: TurnOutcome | null;
  notice?: string | null;
}

/** The outcome of a turn whose text isn't an answer, because the model declined to go on. */
const DECLINED: TurnOutcome = 'declined';

/** A reply with its turn, ready to be changed. */
interface Reply {
  message: ChatMessage;
  turn: ReplyTurn;
}

const NEW_TURN: ReplyTurn = {
  id: null,
  requestId: null,
  state: 'waiting',
  earlierText: '',
  text: '',
  finalText: null,
  notice: '',
  isPlaced: false,
  attachmentIds: [],
};

// Far above the ids that the store counts from 100.
let lastMessageId = 1_000_000;

function nextMessageId(): number {
  lastMessageId += 1;
  return lastMessageId;
}

/** Return *text* with *notice* as its last paragraph. A notice of another type is ignored. */
export function withNotice(text: string, notice: unknown): string {
  if (typeof notice !== 'string' || !notice) return text;
  return text ? `${text}\n\n${notice}` : notice;
}

/** Return the text of two steps, with a tool call between them, as separate paragraphs. */
function joinSteps(earlier: string, later: string): string {
  const isSeparate = !earlier || !later || earlier.endsWith('\n') || later.startsWith('\n');
  return isSeparate ? earlier + later : `${earlier}\n\n${later}`;
}

function showText({ message, turn }: Reply): void {
  const answer = joinSteps(turn.earlierText, turn.finalText ?? turn.text);
  message.text = withNotice(answer, turn.notice);
}

/** Return whether Hachi has still to finish a reply, and nobody told it to stop. */
export function isWorking({ replyTurn }: ChatMessage): boolean {
  return replyTurn?.state === 'waiting' || replyTurn?.state === 'running';
}

/** Return whether events are still to come for a reply. */
export function isUnfinished(message: ChatMessage): boolean {
  return isWorking(message) || message.replyTurn?.state === 'stopping';
}

// ---- Events -----------------------------------------------------------------

/**
 * Give each event to the message of its turn, and add the messages of turns that came from
 * elsewhere. Messages that don't change stay the same objects.
 */
export function applyTurnEvents(messages: ChatMessage[], events: TurnEvent[]): ChatMessage[] {
  const transcript = new Transcript(messages);
  for (const event of events) transcript.apply(event);
  return transcript.messages();
}

/**
 * Put a conversation's history before the messages that this tab has for it.
 *
 * A history from an older version doesn't name its turns, so nothing tells which of them the
 * tab has too. It then replaces what is finished here.
 */
export function replayHistory(messages: ChatMessage[], events: TurnEvent[]): ChatMessage[] {
  if (namesTurns(events)) return applyTurnEvents(messages, events);
  const isReplaced = (message: ChatMessage | undefined) =>
    message?.role === 'hachi' && !message.replyTurn?.id && !isUnfinished(message);
  const kept = messages.filter(
    (message, index) => !isReplaced(message.role === 'you' ? messages[index + 1] : message),
  );
  return applyTurnEvents(kept, events);
}

/** Return whether each saved turn in a history has an id. */
export function namesTurns(events: TurnEvent[]): boolean {
  return events.every((event) => event.event_type !== 'session.turn.started' || event.turn_id);
}

/** Return whether this tab has all that it takes to send the question of a reply again. */
export function canResend(question: ChatMessage | undefined, reply: ChatMessage): boolean {
  // The history has the names of attached files, but not the ids that a message needs.
  return (question?.attachments ?? []).length === (reply.replyTurn?.attachmentIds ?? []).length;
}

/** A place for one message, which is copied before its first change. */
interface Slot {
  message: ChatMessage;
  isCopy: boolean;
}

/**
 * The messages while a batch of events is applied. A batch can be a whole history, so no
 * event makes it go through all messages.
 */
class Transcript {
  /** The messages whose place is known. */
  private readonly placed: Slot[] = [];
  /** Questions and replies of this tab whose turns haven't been seen yet. They stay last. */
  private readonly unplaced = new Map<Slot, Slot[]>();
  private readonly byTurn = new Map<string, Slot>();
  private readonly byRequest = new Map<string, Slot>();
  /** The replies whose turns haven't ended, oldest first. */
  private readonly open = new Set<Slot>();
  /** The reply that the saved history is in the middle of. */
  private saved: Slot | undefined;

  constructor(messages: ChatMessage[]) {
    let question: Slot[] = [];
    for (const message of messages) {
      const slot = { message, isCopy: false };
      if (message.role === 'you') {
        this.placed.push(...question);
        question = [slot];
        continue;
      }
      this.index(slot);
      if (message.replyTurn?.isPlaced === false) this.unplaced.set(slot, [...question, slot]);
      else this.placed.push(...question, slot);
      question = [];
    }
    this.placed.push(...question);
  }

  messages(): ChatMessage[] {
    return [...this.placed, ...[...this.unplaced.values()].flat()].map((slot) => slot.message);
  }

  apply(event: TurnEvent): void {
    const payload = event.payload ?? {};
    switch (event.event_type) {
      case 'session.turn.started':
        this.openSaved(event, textOf(payload, 'user_text') || '(message)');
        break;
      case 'session.chat.started':
        this.start(event, textOf(payload, 'user_input'), textOf(payload, 'request_id'));
        break;
      case 'text.stream.delta':
        this.addText(event, textOf(payload, 'text'));
        break;
      case 'tool.call.started':
      case 'tool.call.completed':
        this.showTool(event, payload);
        break;
      case BUDGET_UNENFORCED:
        for (const card of budgetNoticeCards(payload)) this.addCard(this.find(event), card);
        break;
      case 'session.chat.completed':
        this.end(event, textOf(payload, 'notice'), false, payload.outcome === DECLINED);
        break;
      case 'session.chat.failed':
        this.end(
          event,
          textOf(payload, 'error') || 'Something went wrong. Please try again.',
          true,
        );
        break;
      default:
        break;
    }
  }

  private index(slot: Slot): void {
    const { replyTurn: turn } = slot.message;
    if (!turn) return;
    if (turn.id) this.byTurn.set(turn.id, slot);
    if (turn.requestId) this.byRequest.set(turn.requestId, slot);
    if (turn.state !== 'ended') this.open.add(slot);
    if (turn.state === 'saved') this.saved = slot;
  }

  /** Return the reply of a slot, copied if it isn't yet. */
  private edit(slot: Slot): Reply {
    const { message } = slot;
    if (slot.isCopy && message.replyTurn) return { message, turn: message.replyTurn };
    const turn = { ...NEW_TURN, ...message.replyTurn };
    slot.message = { ...message, cards: [...message.cards], replyTurn: turn };
    slot.isCopy = true;
    return { message: slot.message, turn };
  }

  /** Put a message of this tab behind the turns that came before it. */
  private place(slot: Slot): void {
    const pair = this.unplaced.get(slot);
    if (!pair) return;
    this.unplaced.delete(slot);
    this.placed.push(...pair);
    this.edit(slot).turn.isPlaced = true;
  }

  /**
   * Return the reply that an event belongs to, if it is here. An event without a turn, which
   * only an older history has, belongs to the oldest reply that isn't finished.
   */
  private find({ turn_id }: TurnEvent): Slot | undefined {
    const slot = turn_id
      ? this.byTurn.get(turn_id)
      : (this.saved ?? this.open.values().next().value);
    if (slot) this.place(slot);
    return slot;
  }

  /** Like `find`, and show the answer without its question if the log has lost the start. */
  private findOrAdd(event: TurnEvent): Slot | undefined {
    return this.find(event) ?? (event.turn_id ? this.add(event, null, 'running') : undefined);
  }

  private start(event: TurnEvent, question: string, requestId: string): void {
    if (this.find(event) || !event.turn_id) return;
    const sent = this.byRequest.get(requestId);
    if (!sent) {
      const slot = this.add(event, question, 'running');
      this.edit(slot).turn.requestId = requestId || null;
      return;
    }
    const reply = this.edit(sent);
    if (reply.turn.state === 'ended') {
      reply.turn.id = event.turn_id; // The request failed before this event got here.
    } else {
      // A message that is sent again gets a new turn under the same key.
      Object.assign(reply.turn, {
        id: event.turn_id,
        state: reply.turn.state === 'stopping' ? 'stopping' : 'running',
        earlierText: '',
        text: '',
        notice: '',
      });
      reply.message.error = false;
      showText(reply);
    }
    this.index(sent);
    this.place(sent);
  }

  /** Add a turn from the saved history, which has the whole question and the whole answer. */
  private openSaved(event: TurnEvent, question: string): void {
    this.closeSaved();
    const known = event.turn_id ? this.byTurn.get(event.turn_id) : undefined;
    if (known) Object.assign(this.edit(known).turn, { earlierText: '', text: '' });
    this.saved = known ?? this.add(event, question, 'saved');
  }

  /** Give up on the saved answer that the history doesn't have. */
  private closeSaved(): void {
    if (this.saved?.message.replyTurn?.state === 'saved') {
      this.edit(this.saved).turn.state = 'ended';
      this.open.delete(this.saved);
    }
    this.saved = undefined;
  }

  private add(event: TurnEvent, question: string | null, state: ReplyTurn['state']): Slot {
    const sentAt = eventTimeMs(event);
    const time = sentAt !== undefined ? { ts: sentAt } : {};
    if (question !== null) {
      const { text, attachments } = extractInjectedAttachments(question);
      const files = attachments.map(({ name }) => ({ name, mediaType: '', size: 0 }));
      const message: ChatMessage = {
        id: nextMessageId(),
        role: 'you',
        text,
        cards: [],
        routine: null,
        ...time,
        ...(files.length > 0 ? { attachments: files } : {}),
      };
      this.placed.push({ message, isCopy: true });
    }
    const turn: ReplyTurn = {
      ...NEW_TURN,
      id: event.turn_id ?? null,
      state,
      isPlaced: true,
      ...(sentAt !== undefined ? { startedAt: sentAt } : {}),
    };
    const reply = { role: 'hachi' as const, text: '', cards: [], routine: null, replyTurn: turn };
    const slot: Slot = { message: { id: nextMessageId(), ...reply, ...time }, isCopy: true };
    this.placed.push(slot);
    this.index(slot);
    return slot;
  }

  private addText(event: TurnEvent, text: string): void {
    const slot = text ? this.findOrAdd(event) : undefined;
    if (!slot) return;
    const reply = this.edit(slot);
    if (reply.turn.state === 'lost') resume(reply);
    reply.turn.text += text;
    showText(reply);
  }

  private showTool(event: TurnEvent, payload: Record<string, unknown>): void {
    const slot = this.findOrAdd(event);
    if (!slot) return;
    const reply = this.edit(slot);
    const { turn } = reply;
    if (turn.state === 'lost') resume(reply);
    if (turn.text) {
      turn.earlierText = joinSteps(turn.earlierText, turn.text);
      turn.text = '';
      showText(reply);
    }
    const isDone = event.event_type === 'tool.call.completed' || turn.state === 'ended';
    const name = textOf(payload, 'name') || 'tool';
    const stamp = eventTimeMs(event);
    const existing = reply.message.cards.find(({ key }) => key === `tool-${name}`);
    const knownDetail = turn.state === 'ended' ? (existing?.detail ?? '') : '';
    const inputSummary = formatToolInput(payload.input) || existing?.inputSummary;
    const startedAt = isDone ? existing?.startedAt : (stamp ?? existing?.startedAt ?? Date.now());
    const endedAt = isDone ? (stamp ?? existing?.endedAt ?? Date.now()) : undefined;
    this.addCard(slot, {
      key: `tool-${name}`,
      icon: isDone ? 'circle-check' : 'play',
      title: name,
      status: isDone ? 'done' : 'working',
      cost: 0,
      tool: name,
      ...(inputSummary ? { inputSummary } : {}),
      detail: textOf(payload, 'result_preview') || knownDetail,
      ...(startedAt !== undefined ? { startedAt } : {}),
      ...(endedAt !== undefined ? { endedAt } : {}),
      expanded: false,
    });
  }

  private addCard(slot: Slot | undefined, card: ActionCard): void {
    if (!slot) return;
    const { cards } = this.edit(slot).message;
    const index = cards.findIndex(({ key }) => key === card.key);
    if (index < 0) cards.push(card);
    else cards[index] = { ...card, expanded: cards[index].expanded };
  }

  private end(event: TurnEvent, notice: string, isFailure: boolean, isDeclined = false): void {
    const slot = this.find(event);
    if (!slot) return;
    this.open.delete(slot);
    if (slot === this.saved) this.saved = undefined;
    const reply = this.edit(slot);
    const endedAt = eventTimeMs(event);
    settleCards(reply.message, isFailure || notice !== '', endedAt);
    if (reply.turn.state === 'ended') {
      if (endedAt !== undefined && reply.turn.endedAt === undefined) reply.turn.endedAt = endedAt;
      return; // The answer to the request said it already.
    }
    reply.turn.state = 'ended';
    reply.turn.notice = notice;
    if (endedAt !== undefined) reply.turn.endedAt = endedAt;
    else if (reply.turn.startedAt !== undefined) reply.turn.endedAt = Date.now();
    if (isDeclined) reply.turn.finalText = '';
    reply.message.error = isFailure;
    showText(reply);
  }
}

/** Take back that the connection broke, because the turn goes on. */
function resume(reply: Reply): void {
  reply.turn.state = reply.turn.id ? 'running' : 'waiting';
  reply.turn.notice = '';
  reply.message.error = false;
  showText(reply);
}

/** Settle the tool calls that nothing more is reported about, because their turn has ended. */
function settleCards(message: ChatMessage, wasCutShort: boolean, endedAt?: number): void {
  const end = wasCutShort
    ? ({ status: 'stopped', icon: 'minus' } as const)
    : ({ status: 'done', icon: 'circle-check' } as const);
  message.cards = message.cards.map((card) =>
    card.status === 'working'
      ? { ...card, ...end, ...(endedAt !== undefined ? { endedAt } : {}) }
      : card,
  );
}

function eventTimeMs(event: TurnEvent): number | undefined {
  const parsed = Date.parse(event.time ?? '');
  return Number.isNaN(parsed) ? undefined : parsed;
}

function formatToolInput(raw: unknown): string {
  if (raw === null || raw === undefined) return '';
  if (typeof raw === 'string') return raw.trim().slice(0, 140);
  if (typeof raw !== 'object' || Array.isArray(raw)) return '';
  const parts: string[] = [];
  for (const [key, value] of Object.entries(raw)) {
    if (value === undefined || value === null || value === '') continue;
    const text = typeof value === 'string' ? value : JSON.stringify(value);
    parts.push(`${key}=${text}`);
  }
  const summary = parts.join(', ');
  return summary.length > 140 ? `${summary.slice(0, 137)}...` : summary;
}

function textOf(payload: Record<string, unknown>, key: string): string {
  const value = payload[key];
  return typeof value === 'string' ? value : '';
}

// ---- What this tab does -------------------------------------------------------

function changeReplies(
  messages: ChatMessage[],
  isMeant: (message: ChatMessage) => boolean,
  change: (reply: Reply) => void,
): ChatMessage[] {
  return messages.map((message) => {
    if (message.role !== 'hachi' || !isMeant(message)) return message;
    const copy = { ...message };
    const turn = { ...NEW_TURN, text: message.text, isPlaced: true, ...message.replyTurn };
    copy.replyTurn = turn;
    change({ message: copy, turn });
    return copy;
  });
}

const isReplyTo = (requestId: string) => (message: ChatMessage) =>
  message.replyTurn?.requestId === requestId;

/**
 * Let a reply wait for the turn that answers its message, and put both last.
 *
 * If the message was sent before and the connection broke, its turn may still run, so the
 * reply keeps what it has. After a failure it starts again.
 */
export function awaitTurn(
  messages: ChatMessage[],
  messageId: number,
  requestId: string,
  attachmentIds: string[],
): ChatMessage[] {
  const waiting = changeReplies(
    messages,
    ({ id }) => id === messageId,
    (reply) => {
      if (reply.turn.state === 'lost') {
        resume(reply);
        return;
      }
      Object.assign(reply.turn, NEW_TURN, {
        requestId,
        attachmentIds,
        startedAt: Date.now(),
        endedAt: undefined,
      });
      Object.assign(reply.message, { text: '', error: false, cards: [] });
    },
  );
  return applyTurnEvents(waiting, []); // It puts replies without a place last.
}

/** Let a reply wait for a message that is sent again under another key, and say why. */
export function resendTurn(
  messages: ChatMessage[],
  requestId: string,
  nextRequestId: string,
  notice: string,
): ChatMessage[] {
  return changeReplies(messages, isReplyTo(requestId), (reply) => {
    const { attachmentIds } = reply.turn;
    Object.assign(reply.turn, NEW_TURN, { requestId: nextRequestId, attachmentIds, notice });
    showText(reply);
  });
}

/**
 * Take the answer to the request that sent a message. It is the whole text since the last
 * tool call, so text events that come later change nothing.
 *
 * With a notice, the answer has no text of Hachi's, and the events still bring the rest.
 */
export function answerTurn(
  messages: ChatMessage[],
  requestId: string,
  { turn_id: turnId, response, outcome, notice }: TurnAnswer,
): ChatMessage[] {
  const isReply = isReplyTo(requestId);
  if (!messages.some(isReply)) return messages; // Another conversation is open.
  // The history names no keys, so a short turn can be here twice: as sent, and as saved.
  const twin = messages.findIndex((m) => turnId && m.replyTurn?.id === turnId && !isReply(m));
  const isOfTwin = (index: number) =>
    twin >= 0 && (index === twin || (index === twin - 1 && messages[index].role === 'you'));
  return changeReplies(
    messages.filter((_message, index) => !isOfTwin(index)),
    isReply,
    (reply) => {
      const { message, turn } = reply;
      turn.id = turnId ?? turn.id;
      turn.state = 'ended';
      turn.notice = notice ?? '';
      if (turn.startedAt !== undefined && turn.endedAt === undefined) turn.endedAt = Date.now();
      if (!notice && response) turn.finalText = response;
      if (outcome === DECLINED) turn.finalText = '';
      if (!turnId || twin >= 0) turn.isPlaced = true; // A slash command has no turn.
      message.error = false;
      settleCards(message, Boolean(notice));
      showText(reply);
    },
  );
}

/**
 * Say in a reply why its turn failed, unless it has its answer already.
 *
 * With *isLost*, only the connection broke, so the turn may still go on.
 */
export function failTurn(
  messages: ChatMessage[],
  requestId: string,
  reason: string,
  isLost: boolean,
): ChatMessage[] {
  const isReply = isReplyTo(requestId);
  return changeReplies(
    messages,
    (message) =>
      isReply(message) && (message.replyTurn?.state !== 'ended' || message.error === true),
    (reply) => fail(reply, reason, isLost),
  );
}

/** Say in every unfinished reply that the connection broke, if no request reports on it. */
export function loseTurns(
  messages: ChatMessage[],
  reason: string,
  requests: ReadonlySet<string>,
): ChatMessage[] {
  return changeReplies(
    messages,
    (message) => isUnfinished(message) && !requests.has(message.replyTurn?.requestId ?? ''),
    (reply) => fail(reply, reason, true),
  );
}

function fail(reply: Reply, reason: string, isLost: boolean): void {
  reply.turn.state = isLost ? 'lost' : 'ended';
  reply.turn.notice = reason;
  reply.turn.isPlaced = true;
  reply.message.error = true;
  settleCards(reply.message, true);
  showText(reply);
}

/** Stop waiting for the turns that the person stopped. Their last events are still to come. */
export function stopTurns(messages: ChatMessage[]): ChatMessage[] {
  return changeReplies(messages, isWorking, ({ turn }) => {
    turn.state = 'stopping';
  });
}

/** Wait again for the turns that couldn't be stopped. */
export function continueTurns(messages: ChatMessage[]): ChatMessage[] {
  return changeReplies(
    messages,
    ({ replyTurn }) => replyTurn?.state === 'stopping',
    ({ turn }) => {
      turn.state = turn.id ? 'running' : 'waiting';
    },
  );
}

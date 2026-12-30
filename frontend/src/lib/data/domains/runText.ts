// The streamed text of a turn, as the last lines of the run screen.

import type { TurnEvent } from './chatTranscript';

export const TEXT_EVENT = 'text.stream.delta';

/** The most lines that the run screen keeps. */
export const RUN_LINES_MAX = 400;

interface RunLine {
  text: string;
  tone?: string;
}

/** Return the text that these events bring, in one piece. */
export function textOfEvents(events: TurnEvent[]): string {
  return events
    .map(({ payload }) => (typeof payload?.text === 'string' ? payload.text : ''))
    .join('');
}

/** Return the lines with more text: in the last line if that one is still open, or in a new one. */
export function addRunText(lines: RunLine[], text: string, isLineOpen: boolean): RunLine[] {
  const last = isLineOpen ? lines.at(-1) : undefined;
  const next = last
    ? [...lines.slice(0, -1), { ...last, text: last.text + text }]
    : [...lines, { text }];
  return next.slice(-RUN_LINES_MAX);
}

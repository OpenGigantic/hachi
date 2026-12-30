import { describe, expect, it } from 'vitest';
import type { Session } from '../data/types';
import { listedSessions } from './sessions';

function session(id: string, title: string, turns: number, active = false): Session {
  return { id, title, turns, model: 'sonnet', date: 'today', active };
}

describe('listedSessions', () => {
  it('keeps conversations with a title or a turn', () => {
    const kept = [session('a', 'Weekly summary', 0), session('b', '', 3)];
    expect(listedSessions(kept)).toEqual(kept);
  });

  it('leaves out empty conversations with no name', () => {
    expect(listedSessions([session('a', '', 0), session('b', 'Unnamed session', 0)])).toEqual([]);
  });

  it('keeps the active conversation even while it is empty', () => {
    const active = session('a', '', 0, true);
    expect(listedSessions([active])).toEqual([active]);
  });
});

import type { Session } from '../data/types';

/** The conversations worth listing: the active one, and any other with a title or a turn. */
export function listedSessions(sessions: Session[]): Session[] {
  return sessions.filter(
    (s) => s.active || !(s.turns === 0 && (s.title === 'Unnamed session' || !s.title)),
  );
}

import { afterEach, beforeEach, describe, expect, it, type Mock, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { sessions } from '../../lib/data/fixtures';
import { useStore } from '../../lib/store/store';
import { RecentConversations } from './RecentConversations';

const router = vi.hoisted(() => ({
  navigate: vi.fn(),
  location: { pathname: '/', search: {} as { session?: string } },
}));
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => router.navigate,
  useLocation: () => router.location,
}));

const INITIAL = useStore.getState();
let switchSession: Mock<(sessionId: string) => void>;

beforeEach(() => {
  switchSession = vi.fn<(sessionId: string) => void>();
  useStore.setState({ sessions, switchSession });
  router.location = { pathname: '/', search: {} };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  useStore.setState(INITIAL, true);
});

function list() {
  return within(screen.getByRole('region', { name: 'Recent conversations' }));
}

describe('RecentConversations', () => {
  it('lists the conversations, each with its delete button, marking the active one', () => {
    render(<RecentConversations onOpen={() => undefined} />);

    expect(
      list()
        .getAllByRole('button')
        .map((b) => b.getAttribute('aria-label') ?? b.textContent),
    ).toEqual(sessions.flatMap((s) => [s.title, `Delete ${s.title}`]));
    expect(
      list().getByRole('button', { name: sessions[0].title }).getAttribute('aria-current'),
    ).toBe('true');
    expect(
      list().getByRole('button', { name: sessions[1].title }).hasAttribute('aria-current'),
    ).toBe(false);
  });

  it('marks the past conversation Home is showing instead', () => {
    router.location = { pathname: '/', search: { session: sessions[2].id } };
    render(<RecentConversations onOpen={() => undefined} />);

    expect(
      list().getByRole('button', { name: sessions[2].title }).getAttribute('aria-current'),
    ).toBe('true');
    expect(
      list().getByRole('button', { name: sessions[0].title }).hasAttribute('aria-current'),
    ).toBe(false);
  });

  it('switches to the one you choose and opens Home', () => {
    const onOpen = vi.fn();
    render(<RecentConversations onOpen={onOpen} />);

    fireEvent.click(list().getByRole('button', { name: sessions[1].title }));

    expect(switchSession).toHaveBeenCalledWith(sessions[1].id);
    expect(router.navigate).toHaveBeenCalledWith({ to: '/' });
    expect(onOpen).toHaveBeenCalledOnce();
  });

  it('shows five, then the rest on request, with focus on the first one revealed', () => {
    const many = Array.from({ length: 7 }, (_, i) => ({
      ...sessions[1],
      id: `c${i + 1}`,
      title: `Conversation ${i + 1}`,
    }));
    useStore.setState({ sessions: many });
    render(<RecentConversations onOpen={() => undefined} />);
    expect(list().getAllByRole('button', { name: /^Conversation/ })).toHaveLength(5);

    fireEvent.click(list().getByRole('button', { name: 'Show all' }));

    expect(list().getAllByRole('button', { name: /^Conversation/ })).toHaveLength(7);
    expect(list().queryByRole('button', { name: 'Show all' })).toBeNull();
    expect(document.activeElement).toBe(list().getByRole('button', { name: 'Conversation 6' }));
  });

  it('shows nothing when no conversation is worth listing', () => {
    useStore.setState({ sessions: [{ ...sessions[1], id: 'e', title: '', turns: 0 }] });
    render(<RecentConversations onOpen={() => undefined} />);

    expect(screen.queryByRole('region', { name: 'Recent conversations' })).toBeNull();
  });
});

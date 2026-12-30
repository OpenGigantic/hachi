import '@testing-library/jest-dom/vitest';
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { allowAlways, approve, decline } from '../src/features/approvals/data';
import { ACTIVITY_OPEN_KEY, ACTIVITY_PANEL_ID } from '../src/features/activity/useActivityPanel';
import { initApprovals, sessions } from '../src/lib/data/fixtures';
import { useStore } from '../src/lib/store/store';
import { routeTree } from '../src/routeTree.gen';
import styles from '../src/features/conversation/Conversation.module.css';

// Home places the activity panel beside the conversation. Its approval
// decisions must be the approvals data functions, which update the store and post to
// the gateway (BB-259): a store action or an empty function removes the approval
// while Hachi never hears the decision.

vi.mock('../src/lib/data/client', async (original) => ({
  ...(await original<typeof import('../src/lib/data/client')>()),
  USE_MOCKS: true,
  apiGet: vi.fn().mockResolvedValue({}),
}));
vi.mock('../src/lib/data/domains/voice', async (original) => ({
  ...(await original<typeof import('../src/lib/data/domains/voice')>()),
  getVoiceConfig: vi.fn().mockResolvedValue({ configured: false }),
}));
vi.mock('../src/features/approvals/data', async (original) => ({
  ...(await original<typeof import('../src/features/approvals/data')>()),
  approve: vi.fn(() => Promise.resolve()),
  allowAlways: vi.fn(() => Promise.resolve()),
  decline: vi.fn(() => Promise.resolve()),
}));

const scroll = HTMLElement.prototype.scrollIntoView;
const [first] = initApprovals();

beforeEach(() => {
  localStorage.removeItem(ACTIVITY_OPEN_KEY);
  HTMLElement.prototype.scrollIntoView = vi.fn();
  vi.stubGlobal('scrollTo', vi.fn());
  vi.stubGlobal('matchMedia', () => ({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  useStore.setState({ sessions, approvals: [first], runs: [], routines: [], finished: [] });
});

afterEach(() => {
  cleanup();
  useStore.setState(useStore.getInitialState(), true);
  localStorage.removeItem(ACTIVITY_OPEN_KEY);
  vi.clearAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  HTMLElement.prototype.scrollIntoView = scroll;
});

async function visitHome() {
  const history = createMemoryHistory({ initialEntries: ['/'] });
  render(<RouterProvider router={createRouter({ routeTree, history })} />);
  // The route's component loads as its own chunk; under a full parallel test run that
  // alone can pass Testing Library's default one-second wait.
  return screen.findByRole('complementary', { name: 'Activity' }, { timeout: 5000 });
}

describe('Home: the activity panel', () => {
  it('opens beside the chat and remembers when you close it', async () => {
    await visitHome();
    const toggle = screen.getByRole('button', { name: 'Activity panel' });
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(document.querySelector(`.${styles.root}`)).toHaveClass(styles.withAside);

    fireEvent.click(toggle);

    expect(screen.queryByRole('complementary', { name: 'Activity' })).toBeNull();
    expect(screen.getByRole('button', { name: '1 needs you. Open activity' })).toBeVisible();
    expect(localStorage.getItem(ACTIVITY_OPEN_KEY)).toBe('0');
    expect(document.querySelector(`.${styles.root}`)).not.toHaveClass(styles.withAside);
  });

  it('slides the card away before removing it, as the chat takes the room back', async () => {
    await visitHome();
    const card = document.getElementById(ACTIVITY_PANEL_ID);

    fireEvent.click(screen.getByRole('button', { name: 'Activity panel' }));

    expect(document.querySelector(`.${styles.root}`)).not.toHaveClass(styles.withAside);
    expect(card).toBeInTheDocument();
    expect(card?.closest('[aria-hidden="true"]')).not.toBeNull();
    await waitFor(() => expect(card).not.toBeInTheDocument());
  });

  it('sends Allow once through approve (BB-259)', async () => {
    const panel = within(await visitHome());
    fireEvent.click(panel.getByRole('button', { name: `Allow once: ${first.request}` }));
    expect(approve).toHaveBeenCalledWith(first.id);
  });

  it('sends Decline through decline (BB-259)', async () => {
    const panel = within(await visitHome());
    fireEvent.click(panel.getByRole('button', { name: `Decline: ${first.request}` }));
    expect(decline).toHaveBeenCalledWith(first.id);
  });

  it('sends a confirmed Always allow through allowAlways (BB-259)', async () => {
    const panel = within(await visitHome());
    fireEvent.click(panel.getByRole('button', { name: new RegExp(`^${first.request}`) }));
    vi.useFakeTimers();
    const always = panel.getByRole('button', { name: /^Always allow: / });
    fireEvent.click(always);
    vi.advanceTimersByTime(500);
    fireEvent.click(always);
    expect(allowAlways).toHaveBeenCalledWith(first.id);
  });
});

describe('Home on a phone', () => {
  const WAIT = { timeout: 5000 };

  beforeEach(() => {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query === '(max-width: 767px)',
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
  });

  /** Renders Home and returns the top bar once Home has put its buttons there. */
  async function visitPhoneHome() {
    const history = createMemoryHistory({ initialEntries: ['/'] });
    render(<RouterProvider router={createRouter({ routeTree, history })} />);
    const bar = within(await screen.findByRole('banner', {}, WAIT));
    await bar.findByRole('button', { name: 'New chat' }, WAIT);
    return bar;
  }

  function goToWork(bar: ReturnType<typeof within>) {
    fireEvent.click(bar.getByRole('button', { name: 'Open navigation' }));
    const nav = within(screen.getByRole('navigation', { name: 'Main' }));
    fireEvent.click(nav.getByRole('link', { name: 'Work' }));
  }

  it('puts New chat and Activity in the top bar, in place of the chat header', async () => {
    const bar = await visitPhoneHome();

    expect(bar.getByRole('button', { name: 'Activity, 1 needs you' })).toBeVisible();
    expect(screen.queryByRole('button', { name: /switch conversation$/ })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Activity panel' })).toBeNull();
    expect(screen.queryByRole('complementary', { name: 'Activity' })).toBeNull();
  });

  it('keeps the message bar placeholder short enough for a phone (BB-359)', async () => {
    await visitPhoneHome();

    expect(screen.getByRole('textbox', { name: 'Message Hachi' })).toHaveAttribute(
      'placeholder',
      'Message Hachi',
    );
  });

  it('starts a new chat from the top bar', async () => {
    useStore.setState({
      messages: [{ id: 1, role: 'you', text: 'An earlier question', cards: [] }],
    });
    const bar = await visitPhoneHome();
    expect(screen.getByText('An earlier question')).toBeVisible();

    fireEvent.click(bar.getByRole('button', { name: 'New chat' }));

    expect(screen.queryByText('An earlier question')).toBeNull();
  });

  it('opens activity over the screen, and Escape gives focus back to its button', async () => {
    const bar = await visitPhoneHome();
    const button = bar.getByRole('button', { name: 'Activity, 1 needs you' });

    fireEvent.click(button);
    const sheet = screen.getByRole('dialog', { name: 'Activity' });
    expect(sheet).toHaveAttribute('aria-modal', 'true');
    expect(button).toHaveAttribute('aria-expanded', 'true');
    expect(document.activeElement).toBe(
      within(sheet).getByRole('button', { name: 'Close activity' }),
    );

    fireEvent.keyDown(within(sheet).getByRole('button', { name: 'Close activity' }), {
      key: 'Escape',
    });

    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.activeElement).toBe(button);
  });

  it('hides the app behind the sheet from screen readers until it closes', async () => {
    const bar = await visitPhoneHome();
    const banner = screen.getByRole('banner');
    fireEvent.click(bar.getByRole('button', { name: 'Activity, 1 needs you' }));
    expect(banner.closest('[aria-hidden="true"]')).not.toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Close activity' }));

    expect(banner.closest('[aria-hidden="true"]')).toBeNull();
  });

  it('leaves /sessions out of the message bar, since the menu lists conversations (BB-50)', async () => {
    await visitPhoneHome();

    fireEvent.change(screen.getByRole('textbox', { name: 'Message Hachi' }), {
      target: { value: '/' },
    });

    expect(screen.getByRole('option', { name: /^\/memory/ })).toBeVisible();
    expect(screen.queryByRole('option', { name: /^\/sessions/ })).toBeNull();
  });

  it('slides the sheet away before removing it', async () => {
    const bar = await visitPhoneHome();
    fireEvent.click(bar.getByRole('button', { name: 'Activity, 1 needs you' }));
    const sheet = screen.getByRole('dialog', { name: 'Activity' });

    fireEvent.click(within(sheet).getByRole('button', { name: 'Close activity' }));

    expect(sheet).toBeInTheDocument();
    expect(sheet).toHaveAttribute('aria-hidden', 'true');
    await waitFor(() => expect(sheet).not.toBeInTheDocument());
  });

  it('closes activity from its close button', async () => {
    const bar = await visitPhoneHome();
    fireEvent.click(bar.getByRole('button', { name: 'Activity, 1 needs you' }));

    fireEvent.click(screen.getByRole('button', { name: 'Close activity' }));

    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('sends Allow once from the sheet through approve, on a full-size button (BB-259)', async () => {
    const bar = await visitPhoneHome();
    fireEvent.click(bar.getByRole('button', { name: 'Activity, 1 needs you' }));
    const sheet = within(screen.getByRole('dialog', { name: 'Activity' }));
    const allow = sheet.getByRole('button', { name: `Allow once: ${first.request}` });

    expect(allow).toHaveStyle({ height: '44px' });
    fireEvent.click(allow);

    expect(approve).toHaveBeenCalledWith(first.id);
  });

  it('keeps New chat and Activity to Home', async () => {
    const bar = await visitPhoneHome();

    goToWork(bar);

    await waitFor(() => expect(bar.queryByRole('button', { name: 'New chat' })).toBeNull(), WAIT);
    expect(bar.queryByRole('button', { name: /^Activity/ })).toBeNull();
  });

  it('opens a conversation from the menu on Home, from another page', async () => {
    const bar = await visitPhoneHome();
    goToWork(bar);
    await waitFor(() => expect(bar.queryByRole('button', { name: 'New chat' })).toBeNull(), WAIT);

    fireEvent.click(bar.getByRole('button', { name: 'Open navigation' }));
    const recent = within(screen.getByRole('region', { name: 'Recent conversations' }));
    fireEvent.click(recent.getByRole('button', { name: 'Reply to Priya about Q3' }));

    expect(await bar.findByRole('button', { name: 'New chat' }, WAIT)).toBeVisible();
    expect(useStore.getState().sessions.find((s) => s.active)?.id).toBe('s2');
  });
});

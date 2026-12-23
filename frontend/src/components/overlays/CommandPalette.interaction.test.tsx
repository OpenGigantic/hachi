import '@testing-library/jest-dom/vitest';
import {
  createMemoryHistory,
  createRootRoute,
  createRouter,
  RouterContextProvider,
} from '@tanstack/react-router';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { StrictMode } from 'react';
import { afterEach, beforeAll, describe, expect, it, type MockInstance, vi } from 'vitest';
import { useStore } from '../../lib/store/store';
import { Sidebar } from '../shell/Sidebar';
import { CommandPalette } from './CommandPalette';

beforeAll(() => {
  // jsdom has no layout or scrolling.
  const original = HTMLElement.prototype.scrollIntoView;
  HTMLElement.prototype.scrollIntoView = vi.fn();
  return () => {
    HTMLElement.prototype.scrollIntoView = original;
  };
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  useStore.setState(useStore.getInitialState());
  localStorage.removeItem('hachi.palette.recents');
});

let navigated: MockInstance;

function renderPalette(trigger: React.ReactNode) {
  const router = createRouter({
    routeTree: createRootRoute(),
    history: createMemoryHistory({ initialEntries: ['/'] }),
  });
  navigated = vi.spyOn(router, 'navigate').mockResolvedValue(undefined);
  useStore.setState({ sessions: [] });
  render(
    <StrictMode>
      <RouterContextProvider router={router}>
        {trigger}
        <CommandPalette />
      </RouterContextProvider>
    </StrictMode>,
  );
}

function openPalette() {
  renderPalette(<button type="button">Search</button>);
  const trigger = screen.getByRole('button', { name: 'Search' });
  trigger.focus();
  fireEvent.keyDown(trigger, { key: 'k', ctrlKey: true });
  return screen.getByRole('combobox');
}

describe('Command palette', () => {
  it('keeps an unsent draft and its files out of the routine command', () => {
    const draft = {
      composer: 'My unfinished message',
      pendingAttachments: [{ fileId: 'a1', name: 'a.txt', mediaType: 'text/plain', size: 1 }],
    };
    useStore.setState({ ...draft, streaming: false });
    const search = openPalette();
    fireEvent.change(search, { target: { value: 'Create a routine' } });
    fireEvent.keyDown(search, { key: 'Enter' });
    expect(useStore.getState()).toMatchObject({ ...draft, streaming: false });
    expect(useStore.getState().toasts.at(-1)?.message).toMatch(/conversation draft/i);
  });

  it('remembers the trigger while the app behind the palette is inert', () => {
    renderPalette(<button type="button">Search</button>);
    const trigger = screen.getByRole('button', { name: 'Search' });
    trigger.focus();
    // jsdom allows focus inside an inert page, unlike a browser (BB-268).
    const focus = trigger.focus.bind(trigger);
    vi.spyOn(trigger, 'focus').mockImplementation(() => {
      if (!useStore.getState().palette.open) focus();
    });
    fireEvent.keyDown(trigger, { key: 'k', ctrlKey: true });
    fireEvent.keyDown(screen.getByRole('combobox'), { key: 'Escape' });
    expect(trigger).toHaveFocus();
  });

  it('returns focus to the menu when the search button is in a closed phone drawer', () => {
    vi.stubGlobal('matchMedia', () => ({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    renderPalette(<Sidebar />);
    const menu = screen.getByRole('button', { name: 'Open navigation' });
    fireEvent.click(menu);
    fireEvent.click(screen.getByRole('button', { name: /Search or jump/ }));
    fireEvent.keyDown(screen.getByRole('combobox'), { key: 'Escape' });
    expect(menu).toHaveAttribute('aria-expanded', 'false');
    expect(menu).toHaveFocus();
  });

  it('keeps keyboard focus in search while the selection wraps, then runs the match', () => {
    const search = openPalette();
    expect(search).toHaveAccessibleName('Search commands');
    expect(search).toHaveFocus();
    const options = screen.getAllByRole('option');
    fireEvent.keyDown(search, { key: 'ArrowUp' });
    expect(search).toHaveAttribute('aria-activedescendant', options.at(-1)?.id);
    fireEvent.keyDown(search, { key: 'ArrowDown' });
    expect(search).toHaveAttribute('aria-activedescendant', options[0].id);
    fireEvent.keyDown(search, { key: 'ArrowDown' });
    fireEvent.change(search, { target: { value: 'setup' } });
    const match = screen.getByRole('option', { name: 'Re-run setup', selected: true });
    expect(search).toHaveAttribute('aria-activedescendant', match.id);
    expect(search).toHaveFocus();
    expect(screen.getByRole('status')).toHaveTextContent('1 result');
    fireEvent.keyDown(search, { key: 'Enter' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(useStore.getState().setup.open).toBe(true);
  });

  it.each(['ArrowDown', 'Enter', 'Escape'])(
    'leaves %s to the input method during composition (BB-290)',
    (key) => {
      const search = openPalette();
      fireEvent.change(search, { target: { value: 'setup' } });
      expect(fireEvent.keyDown(search, { key, isComposing: true })).toBe(true);
      expect(search).toHaveFocus();
      expect(useStore.getState().setup.open).toBe(false);
    },
  );

  it('announces an empty search without pointing at a missing option (BB-290)', () => {
    const search = openPalette();
    fireEvent.change(search, { target: { value: 'zzzz' } });
    expect(search).not.toHaveAttribute('aria-activedescendant');
    expect(screen.queryByRole('option')).not.toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent(/no matches/i);
    fireEvent.keyDown(search, { key: 'ArrowUp' });
    fireEvent.keyDown(search, { key: 'Enter' });
    const clear = screen.getByRole('button', { name: 'Clear search' });
    clear.focus();
    fireEvent.click(clear);
    expect(search).toHaveValue('');
    expect(search).toHaveFocus();
    expect(screen.getByRole('option', { selected: true })).toHaveTextContent('Go to Today');
  });

  it('offers a clicked command first when the palette reopens', () => {
    const search = openPalette();
    const setup = screen.getByRole('option', { name: 'Re-run setup' });
    fireEvent.mouseMove(setup);
    expect(search).toHaveAttribute('aria-activedescendant', setup.id);
    fireEvent.click(setup);
    expect(useStore.getState().setup.open).toBe(true);
    useStore.getState().closeSetup();
    fireEvent.keyDown(window, { key: 'k', metaKey: true });
    const recent = screen.getByRole('group', { name: 'Recent' });
    expect(within(recent).getByRole('option', { selected: true })).toHaveTextContent(
      'Re-run setup',
    );
  });

  it('cycles between search and close, and returns focus on dismissal', () => {
    const search = openPalette();
    const close = screen.getByRole('button', { name: 'Close command palette' });
    fireEvent.keyDown(search, { key: 'Tab', shiftKey: true });
    expect(close).toHaveFocus();
    fireEvent.keyDown(close, { key: 'Tab' });
    expect(search).toHaveFocus();
    fireEvent.click(close);
    const trigger = screen.getByRole('button', { name: 'Search' });
    expect(trigger).toHaveFocus();
    fireEvent.keyDown(trigger, { key: 'k', metaKey: true });
    fireEvent.keyDown(screen.getByRole('combobox'), { key: 'Escape' });
    expect(trigger).toHaveFocus();
  });

  describe('search in past conversations (BB-451)', () => {
    const match = {
      session_id: 'saved-7',
      title: 'Summer plans',
      excerpt: 'Plan my holiday in Zanzibar with the children',
      said_at: '2026-12-20T10:00:00+00:00',
    };
    const fetchMock = vi.fn<typeof fetch>();

    function searchFor(value: string, results: object[]) {
      fetchMock.mockReset();
      fetchMock.mockImplementation(async () => new Response(JSON.stringify({ results })));
      vi.stubGlobal('fetch', fetchMock);
      const search = openPalette();
      fireEvent.change(search, { target: { value } });
      return search;
    }

    it('lists what was said, and opens that conversation', async () => {
      const search = searchFor('zanzibar', [match]);

      const option = await screen.findByRole('option', { name: /holiday in Zanzibar/ });
      expect(option).toHaveTextContent('Summer plans');
      expect(option).toHaveAttribute('aria-selected', 'true');
      fireEvent.keyDown(search, { key: 'Enter' });

      expect(navigated).toHaveBeenCalledWith({
        to: '/conversation',
        search: { session: 'saved-7' },
      });
      expect(localStorage.getItem('hachi.palette.recents')).toBeNull();
    });

    it('sends one request for a word that is typed at once, and none for a letter', async () => {
      const search = searchFor('z', []);
      fireEvent.change(search, { target: { value: 'zan' } });
      fireEvent.change(search, { target: { value: 'zanzibar' } });
      await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());

      expect(fetchMock).toHaveBeenCalledOnce();
      expect(String(fetchMock.mock.calls[0][0])).toContain('query=zanzibar');
    });

    it('still finds commands when the gateway does not answer', async () => {
      const search = searchFor('setup', []);
      fetchMock.mockRejectedValue(new TypeError('Failed to fetch'));

      expect(screen.getByRole('option', { name: 'Re-run setup' })).toBeInTheDocument();
      await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
      expect(search).toHaveFocus();
      expect(screen.getByRole('status')).toHaveTextContent('1 result');
    });
  });
});

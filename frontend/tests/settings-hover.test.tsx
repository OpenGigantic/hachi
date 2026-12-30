import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useStore } from '../src/lib/store/store';
import { SETTINGS_PAGE_ID } from '../src/lib/ui/settingsSections';
import { routeTree } from '../src/routeTree.gen';
import { type CssModules, allRules, shadowed } from './state-rules';

// Regression guard for BB-234 (the BB-201 pattern): buttons on Settings used classes
// whose `:hover` rules change `background` or `border-color`, while setting those
// properties inline, so hover never showed.

vi.mock('../src/lib/data/domains/config', () => ({
  loadConfig: vi.fn(() => Promise.resolve()),
}));

vi.mock('../src/features/settings/data', async (original) => ({
  ...(await original<typeof import('../src/features/settings/data')>()),
  getProviders: () =>
    Promise.resolve({
      providers: [
        {
          name: 'Work',
          kind: 'anthropic',
          model: '',
          base_url: null,
          allowed_models: [],
          headers: {},
          configured: true,
        },
      ],
    }),
  getRouting: () => Promise.resolve({ default_model: '', capabilities: [] }),
  listAllModels: () => Promise.resolve({}),
}));

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: (_q: string) => ({
    matches: false,
    addEventListener: () => {},
    removeEventListener: () => {},
  }),
});

const MODULES: CssModules = import.meta.glob<{ default: Record<string, string> }>(
  [
    '../src/features/settings/components/**/*.module.css',
    '../src/components/ui/{ChoiceList,SegmentedControl,Switch}.module.css',
  ],
  { eager: true },
);

describe('Settings: inline styles must not shadow hover and focus rules (BB-234)', () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    useStore.setState(useStore.getInitialState(), true);
  });

  it('every hover and focus rule across Settings sections can apply', async () => {
    useStore.setState({ configLoaded: true, allowedFolders: ['/work'] });
    const router = createRouter({
      routeTree,
      history: createMemoryHistory({ initialEntries: ['/settings'] }),
    });
    const { container } = render(<RouterProvider router={router} />);
    const menu = within(await screen.findByRole('navigation', { name: 'Settings sections' }));
    const rules = allRules(MODULES);
    for (const label of ['General', 'Permissions', 'Spending', 'Models', 'Voice']) {
      fireEvent.click(menu.getByRole('link', { name: label }));
      await screen.findByRole('heading', { name: label, level: 1 });
      const page = container.querySelector<HTMLElement>(`#${SETTINGS_PAGE_ID}`);
      if (!page) throw new Error('The settings show no page.');
      await waitFor(() =>
        expect(shadowed(page, rules).checked, label).toBeGreaterThanOrEqual(
          // No control of the voice page has a hover rule yet.
          label === 'Voice' ? 0 : 1,
        ),
      );
      expect(shadowed(container, rules).findings).toEqual([]);
    }
  });
});

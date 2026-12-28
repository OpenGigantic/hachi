import '@testing-library/jest-dom/vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { loadIntegrations } from '../src/lib/data/domains/integrations';
import type { IntegrationExtended } from '../src/lib/data/domains/integrations';
import { integrations, mcpServers } from '../src/lib/data/fixtures';
import type { Integration } from '../src/lib/data/types';
import { useStore } from '../src/lib/store/store';
import { Route } from '../src/routes/integrations';

// Guards for small fixes on the Integrations route. They sit in `tests/` because
// a test file in `src/routes` would be picked up as a route. The route's component
// is code-split, so each test waits for it to load.

vi.mock('../src/lib/data/domains/integrations', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/lib/data/domains/integrations')>();
  return { ...actual, loadIntegrations: vi.fn(() => Promise.resolve()) };
});

const INITIAL = useStore.getState();

function show(integrations: Integration[] = []) {
  const Integrations = Route.options.component;
  if (!Integrations) throw new Error('the integrations route has no component');
  useStore.setState({
    integrations,
    mcpServers,
    loaded: { ...useStore.getState().loaded, integrations: true },
  });
  return render(<Integrations />);
}

function backdrop(): HTMLElement {
  const el = screen.getByRole('dialog', { name: 'Add MCP server' }).parentElement;
  if (!el) throw new Error('the dialog has no backdrop');
  return el;
}

afterEach(() => {
  cleanup();
  useStore.setState(INITIAL, true);
});

describe('Integrations: Add MCP server dialog (BB-278)', () => {
  it('keeps what you typed when you click the backdrop', async () => {
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Add MCP server' }));
    fireEvent.change(screen.getByLabelText(/Server name/), { target: { value: 'github' } });

    fireEvent.click(backdrop());

    expect(screen.getByRole('dialog', { name: 'Add MCP server' })).toBeTruthy();
    expect(screen.getByLabelText<HTMLInputElement>(/Server name/).value).toBe('github');
  });

  it('closes on a backdrop click while the form is still empty', async () => {
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Add MCP server' }));

    fireEvent.click(backdrop());

    expect(screen.queryByRole('dialog', { name: 'Add MCP server' })).toBeNull();
  });
});

it('identifies each server in the switch name, including when the table collapses', async () => {
  show();
  for (const server of mcpServers) {
    expect(await screen.findByRole('switch', { name: `Enable ${server.name}` })).toBeTruthy();
  }
});

describe('Integrations: MCP server remove button (BB-287)', () => {
  it('shows a trash icon, not a dash that reads as an empty value', async () => {
    show();

    const remove = await screen.findByRole('button', { name: 'Remove filesystem' });
    const icon = remove.querySelector('svg');
    // The first path of the trash icon in Icon.tsx.
    expect(icon?.innerHTML).toContain('M3 6h18');
    expect(remove.textContent).toBe('');
  });
});

const githubBase: IntegrationExtended = {
  id: 'github',
  icon: 'github',
  name: 'Github',
  can: 'Browse repos, issues, and PRs; gated writes',
  status: 'connected',
  risky: true,
  auth_type: 'oauth2',
  connected: true,
  configured: true,
  credential_fields: [],
  source: 'gh',
  gh_cli: { installed: true, authenticated: true },
};

describe('Integrations: GitHub gh CLI', () => {
  it('uses the gh CLI login instead of asking for OAuth client credentials', async () => {
    show([githubBase]);

    expect(await screen.findByText('Using the gh CLI login on this machine.')).toBeTruthy();
    expect(screen.queryByText(/Admin needs to set OAuth client credentials/)).toBeNull();
    const load = vi.mocked(loadIntegrations);
    load.mockClear();
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(load).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('button', { name: 'Disconnect integration' })).toBeNull();
  });

  it('tells you to run gh auth login when gh is installed but logged out', async () => {
    show([
      {
        ...githubBase,
        status: 'none',
        connected: false,
        configured: false,
        source: null,
        gh_cli: { installed: true, authenticated: false },
      },
    ]);

    const load = vi.mocked(loadIntegrations);
    load.mockClear();

    expect(
      await screen.findByText('Run gh auth login in your terminal, then check again.'),
    ).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await waitFor(() => expect(load).toHaveBeenCalledTimes(1));
  });

  it('offers the gh CLI when it is not installed and OAuth is not configured', async () => {
    show([
      {
        ...githubBase,
        status: 'none',
        connected: false,
        configured: false,
        source: null,
        gh_cli: { installed: false, authenticated: false },
      },
    ]);

    expect(
      await screen.findByText(
        'Install the gh CLI and run gh auth login, or set OAuth client credentials.',
      ),
    ).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Needs setup' })).toBeDisabled();
  });
});

describe('Integrations: web search without a provider (BB-451)', () => {
  it('says that search is not set up, and claims no fallback', async () => {
    show();
    const tavily = { ...integrations[0], id: 'tavily', fallback_active: true };
    act(() => useStore.setState({ integrations: [tavily] }));

    expect((await screen.findByRole('status')).textContent).toBe(
      "Web search isn't set up. Connect Tavily below so that Hachi can search the web.",
    );
  });
});

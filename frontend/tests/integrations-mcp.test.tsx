import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { integrations, mcpServers } from '../src/lib/data/fixtures';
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

function show() {
  const Integrations = Route.options.component;
  if (!Integrations) throw new Error('the integrations route has no component');
  useStore.setState({
    integrations: [],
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

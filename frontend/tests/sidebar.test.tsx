import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { initApprovals, sessions } from '../src/lib/data/fixtures';
import { Sidebar } from '../src/components/shell/Sidebar';
import { useStore } from '../src/lib/store/store';
import { phoneBlock, ruleBody, stylesheet } from './module-css';

const INITIAL = useStore.getState();

vi.mock('@tanstack/react-router', () => ({
  Link: ({ to, children, ...rest }: { to: string; children: React.ReactNode }) => (
    <a href={to} {...rest}>
      {children}
    </a>
  ),
  useNavigate: () => vi.fn(),
  useLocation: () => ({ pathname: '/', search: {} }),
}));

/** jsdom has no matchMedia; answer the phone-width query the shell asks. */
function stubViewport(phone: boolean) {
  vi.stubGlobal('matchMedia', () => ({
    matches: phone,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  useStore.setState(INITIAL, true);
  useStore.getState().setOperator(false);
});

describe('Sidebar on desktop (BB-284)', () => {
  it('shows a streaming reply as work unless a decision needs you', () => {
    stubViewport(false);
    useStore.setState({ streaming: true, approvals: [], runs: [] });
    render(<Sidebar />);
    expect(screen.getByRole('img', { name: 'Hachi is working' })).toBeTruthy();
    act(() => useStore.setState({ approvals: initApprovals() }));
    expect(screen.getByRole('img', { name: 'Hachi is blocked and needs you' })).toBeTruthy();
  });

  it('exposes the links as a navigation landmark', () => {
    stubViewport(false);
    render(<Sidebar />);

    const nav = screen.getByRole('navigation', { name: 'Main' });
    expect(within(nav).getByRole('link', { name: 'Settings' })).toBeTruthy();
  });

  it('names the search button by the text it shows', () => {
    stubViewport(false);
    render(<Sidebar />);

    expect(screen.getByRole('button', { name: /^Search or jump/ })).toBeTruthy();
  });

  it('toggles operator view from anywhere on its row', () => {
    stubViewport(false);
    render(<Sidebar />);

    fireEvent.click(screen.getByText('operator view'));

    expect(screen.getByRole('switch', { name: /operator view/i })).toHaveProperty('checked', true);
  });

  it('shows the Hachi version below Settings and above operator view when loaded', () => {
    stubViewport(false);
    useStore.setState({ gatewayVersion: '0.4.0' });
    render(<Sidebar />);

    const settingsLink = screen.getByRole('link', { name: 'Settings' });
    const versionText = screen.getByText('hachi v0.4.0');
    const operatorLabel = screen.getByText('operator view');

    expect(
      settingsLink.compareDocumentPosition(versionText) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(
      versionText.compareDocumentPosition(operatorLabel) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it('does not double-prefix a version that already starts with v', () => {
    stubViewport(false);
    useStore.setState({ gatewayVersion: 'v0.4.0' });
    render(<Sidebar />);

    expect(screen.getByText('hachi v0.4.0')).toBeTruthy();
  });

  it('omits the version row when no gateway version is loaded yet', () => {
    stubViewport(false);
    useStore.setState({ gatewayVersion: null });
    render(<Sidebar />);

    expect(screen.queryByText(/^hachi v/)).toBeNull();
  });
});

describe('Sidebar drawer on a phone (BB-269)', () => {
  it('moves focus to search each time the drawer opens', () => {
    stubViewport(true);
    render(<Sidebar />);
    const menu = screen.getByRole('button', { name: 'Open navigation' });
    menu.focus();
    fireEvent.click(menu);
    const search = screen.getByRole('button', { name: /^Search or jump/ });
    expect(document.activeElement).toBe(search);

    fireEvent.keyDown(document, { key: 'Escape' });
    fireEvent.click(menu);
    expect(document.activeElement).toBe(search);
  });

  it('has its own close button, which gives focus back to the menu button (BB-269)', () => {
    stubViewport(true);
    render(<Sidebar />);
    const menu = screen.getByRole('button', { name: 'Open navigation' });
    fireEvent.click(menu);
    const drawer = within(screen.getByRole('complementary', { name: 'Menu' }));

    fireEvent.click(drawer.getByRole('button', { name: 'Close menu' }));

    expect(menu.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(menu);
  });

  it('returns focus to the menu button when Escape closes it', () => {
    stubViewport(true);
    render(<Sidebar />);
    const menu = screen.getByRole('button', { name: 'Open navigation' });

    fireEvent.click(menu);
    within(screen.getByRole('navigation', { name: 'Main' }))
      .getByRole('link', { name: 'Work' })
      .focus();
    fireEvent.keyDown(document, { key: 'Escape' });

    expect(menu.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(menu);
  });

  it('closes when focus leaves it for the page behind', () => {
    stubViewport(true);
    render(
      <>
        <Sidebar />
        <button type="button">On the page</button>
      </>,
    );
    const menu = screen.getByRole('button', { name: 'Open navigation' });

    fireEvent.click(menu);
    fireEvent.blur(screen.getByRole('link', { name: 'Settings' }), {
      relatedTarget: screen.getByRole('button', { name: 'On the page' }),
    });

    expect(menu.getAttribute('aria-expanded')).toBe('false');
  });

  it('stays open when a tap inside it moves focus nowhere', () => {
    stubViewport(true);
    render(<Sidebar />);
    const menu = screen.getByRole('button', { name: 'Open navigation' });

    fireEvent.click(menu);
    fireEvent.blur(screen.getByRole('link', { name: 'Settings' }));

    expect(menu.getAttribute('aria-expanded')).toBe('true');
  });
});

describe('Phone top bar', () => {
  it('shows its edge once the page under it scrolls, and not before', () => {
    stubViewport(true);
    render(
      <>
        <Sidebar />
        <main id="hachi-main">
          <div data-testid="page" />
        </main>
      </>,
    );
    const bar = screen.getByRole('banner');
    expect(bar.hasAttribute('data-scrolled')).toBe(false);

    const page = screen.getByTestId('page');
    Object.defineProperty(page, 'clientHeight', { configurable: true, value: 400 });
    Object.defineProperty(page, 'scrollHeight', { configurable: true, value: 1200 });
    act(() => {
      page.scrollTop = 80;
      fireEvent.scroll(page);
    });

    expect(bar.getAttribute('data-scrolled')).toBe('true');
  });
});

describe('Sidebar drawer: recent conversations', () => {
  it('lists them in the phone menu, and closes the menu when you choose one', () => {
    const switchSession = vi.fn();
    useStore.setState({ sessions, switchSession });
    stubViewport(true);
    render(<Sidebar />);
    const menu = screen.getByRole('button', { name: 'Open navigation' });
    fireEvent.click(menu);

    fireEvent.click(
      within(screen.getByRole('region', { name: 'Recent conversations' })).getByRole('button', {
        name: sessions[1].title,
      }),
    );

    expect(switchSession).toHaveBeenCalledWith(sessions[1].id);
    expect(menu.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(menu);
  });

  it('leaves them out of the desktop sidebar, which has the conversation picker', () => {
    useStore.setState({ sessions });
    stubViewport(false);
    render(<Sidebar />);

    expect(screen.queryByRole('region', { name: 'Recent conversations' })).toBeNull();
  });
});

describe('Sidebar layout rules (BB-269)', () => {
  // The link list was a scroller squeezed between the search box and the budget
  // widget, so the System group sat below its fold on a laptop and in the drawer.
  it('lets the drawer scroll as one piece instead of clipping the link list', () => {
    const phone = phoneBlock(stylesheet('../src/components/shell/Sidebar.module.css'));
    expect(ruleBody(phone, 'nav')).toMatch(/flex\s*:\s*none/);
    expect(ruleBody(phone, 'nav')).toMatch(/overflow-y\s*:\s*visible/);
  });

  it('covers the screen from the top, so the top bar never cuts into it (BB-360)', () => {
    // The drawer sat below a fixed offset while the bar sat in the page's flow, so any
    // shift between them showed the chat in a strip under the bar.
    const phone = phoneBlock(stylesheet('../src/styles/responsive.css'));
    expect(ruleBody(phone, 'hachi-sidebar-drawer')).toMatch(/top\s*:\s*0/);
    const backdrop = ruleBody(phone, 'hachi-drawer-backdrop');
    expect(backdrop).toMatch(/inset\s*:\s*0/);
    expect(backdrop).not.toMatch(/top\s*:/);
  });

  it('sizes the links in the stylesheet, compact on desktop and touch-sized on a phone', () => {
    const css = stylesheet('../src/styles/interactive.css');
    expect(ruleBody(css, 'hachi-nav-item')).toMatch(
      /padding\s*:\s*var\(--space-1\) var\(--space-3\)/,
    );
    expect(
      ruleBody(phoneBlock(stylesheet('../src/styles/responsive.css')), 'hachi-nav-item'),
    ).toMatch(/min-height\s*:/);
  });
});

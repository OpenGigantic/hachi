import React, { useState, useEffect, useCallback, useRef } from 'react';
import { useNavigate, useLocation } from '@tanstack/react-router';
import { Icon } from '../icons/Icon';
import { HachiMascot } from '../brand/HachiMascot';
import { Switch } from '../ui/Switch';
import { NavItem } from './NavItem';
import { BudgetWidget } from './BudgetWidget';
import { RecentConversations } from './RecentConversations';
import { RoundIconButton } from '../ui/RoundIconButton';
import { TopBarSlot } from './TopBarSlot';
import { usePageScrolled } from './usePageScrolled';
import { SummonJarvisButton } from '../../features/jarvis/components/SummonJarvisButton';
import { useStore } from '../../lib/store/store';
import { useHachiStatus } from '../../lib/hooks/useHachiStatus';
import { useIsMobile } from '../../lib/hooks/useMediaQuery';
import { isMac } from '../../lib/ui/platform';
import styles from './Sidebar.module.css';

interface NavEntry {
  key: string;
  route: string;
  label: string;
  icon: string;
}

interface NavGroup {
  label: string | null;
  items: NavEntry[];
}

const NAV_GROUPS: NavGroup[] = [
  {
    label: null,
    items: [
      { key: 'home', route: '/', label: 'Home', icon: 'home' },
      { key: 'work', route: '/work', label: 'Work', icon: 'work' },
      { key: 'approvals', route: '/approvals', label: 'The leash', icon: 'leash' },
      { key: 'memory', route: '/memory', label: 'Memory', icon: 'memory' },
    ],
  },
  {
    label: 'Build',
    items: [
      { key: 'skills', route: '/skills', label: 'The library', icon: 'skills' },
      { key: 'og', route: '/og', label: 'OG explorer', icon: 'network' },
      { key: 'authoring', route: '/authoring', label: 'Authoring', icon: 'file-code' },
    ],
  },
  {
    label: 'System',
    items: [
      { key: 'integrations', route: '/integrations', label: 'Integrations', icon: 'plug' },
      { key: 'review', route: '/review', label: 'Review', icon: 'eye' },
      { key: 'settings', route: '/settings', label: 'Settings', icon: 'settings' },
    ],
  },
];

const OPERATOR_SWITCH_ID = 'hachi-operator-view-switch';

/** Inner sidebar contents, shared between desktop fixed sidebar and mobile drawer. */
function SidebarContents({
  onNavClick,
  searchRef,
}: {
  onNavClick?: () => void;
  searchRef?: React.Ref<HTMLButtonElement>;
}) {
  const location = useLocation();

  const navigate = useNavigate();
  const operator = useStore((s) => s.operator);
  const setOperator = useStore((s) => s.setOperator);
  const openPalette = useStore((s) => s.openPalette);
  const spent = useStore((s) => s.spent);
  const budget = useStore((s) => s.budget);
  const gatewayVersion = useStore((s) => s.gatewayVersion);
  const setWorkFilter = useStore((s) => s.setWorkFilter);
  const { state, label, pendingApprovals } = useHachiStatus();

  const currentPath = location.pathname;
  const versionLabel = gatewayVersion
    ? gatewayVersion.startsWith('v')
      ? gatewayVersion
      : `v${gatewayVersion}`
    : null;

  const handleBudgetClick = () => {
    setWorkFilter('spend');
    navigate({ to: '/work' });
    onNavClick?.();
  };

  return (
    <>
      {/* Mascot: the phone menu shows it smaller, in its header */}
      {!onNavClick && (
        <div className={styles.mascot} role="img" aria-label={label}>
          <HachiMascot state={state} scale={3} decor={false} />
        </div>
      )}

      {/* Search / palette button */}
      <button
        ref={searchRef}
        type="button"
        className="hachi-sidebar-search-btn"
        aria-keyshortcuts={isMac() ? 'Meta+K' : 'Control+K'}
        onClick={() => {
          // The palette needs a visible focus target after the drawer closes.
          onNavClick?.();
          openPalette();
        }}
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: '9px',
          width: '100%',
          height: '44px',
          padding: '0 11px',
          marginBottom: '14px',
          borderRadius: '10px',
          border: '0.5px solid var(--hachi-line)',
          color: 'var(--hachi-muted)',
          cursor: 'pointer',
          font: 'inherit',
          fontSize: '13px',
          transition: 'background var(--dur) var(--ease)',
        }}
      >
        <Icon name="search" size={15} />
        <span style={{ flex: 1, textAlign: 'left', whiteSpace: 'nowrap' }}>Search or jump…</span>
        {!onNavClick && (
          <span
            style={{
              fontFamily: 'var(--font-mono)',
              fontSize: '11px',
              border: '0.5px solid var(--hachi-line)',
              borderRadius: '5px',
              padding: '1px 5px',
              whiteSpace: 'nowrap',
            }}
          >
            {isMac() ? '⌘K' : 'Ctrl K'}
          </span>
        )}
      </button>

      {/* A phone has no conversation picker, so the menu lists conversations. */}
      {onNavClick && <RecentConversations onOpen={onNavClick} />}

      {/* Nav list: flexes and scrolls when taller than the sidebar, so the
          operator toggle and budget widget below it are never clipped. */}
      <nav aria-label="Main" className={`hachi-scroll ${styles.nav}`}>
        {NAV_GROUPS.map((group, gi) => (
          <React.Fragment key={group.label ?? '__primary'}>
            {gi > 0 && (
              <hr
                style={{
                  border: 'none',
                  borderTop: '0.5px solid var(--hachi-line)',
                  margin: '6px 0 2px',
                }}
              />
            )}
            {group.label && (
              <span
                style={{
                  padding: '2px 12px',
                  fontSize: '12px',
                  fontWeight: 500,
                  color: 'var(--hachi-muted)',
                  letterSpacing: '0.01em',
                }}
              >
                {group.label}
              </span>
            )}
            {group.items.map((item) => {
              const isActive = currentPath === item.route;
              const badge = item.key === 'approvals' ? pendingApprovals : undefined;
              return (
                <NavItem
                  key={item.key}
                  label={item.label}
                  icon={item.icon}
                  active={isActive}
                  badge={badge}
                  route={item.route}
                  onNavigate={onNavClick}
                />
              );
            })}
          </React.Fragment>
        ))}
      </nav>

      {/* Hachi version: sits below Settings and right above operator view. */}
      {versionLabel && <p className={styles.version}>{`hachi ${versionLabel}`}</p>}

      {/* Operator view toggle: the icon and text are the switch's label, so the
          whole row toggles it. */}
      <div
        className="hachi-sidebar-operator-toggle"
        style={{
          display: 'flex',
          alignItems: 'center',
          padding: '0 12px',
          marginBottom: '10px',
          borderRadius: '10px',
          background: 'transparent',
          transition: 'background var(--dur) var(--ease)',
          minHeight: '44px',
        }}
      >
        <label
          htmlFor={OPERATOR_SWITCH_ID}
          style={{
            display: 'flex',
            alignItems: 'center',
            alignSelf: 'stretch',
            gap: '10px',
            flex: 1,
            cursor: 'pointer',
          }}
        >
          <span style={{ color: 'var(--hachi-muted)', display: 'inline-flex' }}>
            <Icon name="cpu" size={17} />
          </span>
          <span style={{ fontSize: '13px', color: 'var(--hachi-ink)' }}>operator view</span>
        </label>
        <Switch
          id={OPERATOR_SWITCH_ID}
          checked={operator}
          onChange={(v) => setOperator(v)}
          ariaLabel="Operator view"
        />
      </div>

      {/* macOS-only Jarvis desktop companion */}
      <SummonJarvisButton onBeforeOpen={onNavClick} />

      {/* Budget widget */}
      <BudgetWidget spent={spent} budget={budget} onClick={handleBudgetClick} />
    </>
  );
}

export function Sidebar() {
  const isMobile = useIsMobile();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const menuButtonRef = useRef<HTMLButtonElement>(null);
  const searchRef = useRef<HTMLButtonElement>(null);
  const location = useLocation();
  const isPageScrolled = usePageScrolled('hachi-main', location.pathname);
  const { state, label } = useHachiStatus();

  // Close drawer on route change
  useEffect(() => {
    setDrawerOpen(false);
  }, [location.pathname]);

  const dismissDrawer = useCallback(() => {
    setDrawerOpen(false);
    menuButtonRef.current?.focus();
  }, []);

  // Close drawer on Escape
  const handleKeyDown = useCallback(
    (e: KeyboardEvent) => {
      if (e.key === 'Escape' && drawerOpen) dismissDrawer();
    },
    [drawerOpen, dismissDrawer],
  );

  useEffect(() => {
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [handleKeyDown]);

  // Prevent body scroll when drawer is open
  useEffect(() => {
    if (isMobile && drawerOpen) {
      document.body.style.overflow = 'hidden';
      searchRef.current?.focus();
      return () => {
        document.body.style.overflow = '';
      };
    }
  }, [isMobile, drawerOpen]);

  if (isMobile) {
    return (
      <>
        {/* Top bar: always visible on mobile */}
        <div
          className="hachi-topbar"
          role="banner"
          data-scrolled={isPageScrolled ? 'true' : undefined}
        >
          <RoundIconButton
            ref={menuButtonRef}
            icon={drawerOpen ? 'x' : 'menu'}
            label={drawerOpen ? 'Close navigation' : 'Open navigation'}
            isExpanded={drawerOpen}
            controls="hachi-drawer"
            onClick={() => setDrawerOpen((v) => !v)}
          />
          <span className="hachi-topbar-title">hachi</span>
          <TopBarSlot />
        </div>

        {/* Backdrop: always mounted; opacity driven by data-open so transition fires */}
        <div
          className="hachi-drawer-backdrop"
          data-open={drawerOpen ? 'true' : 'false'}
          aria-hidden="true"
          onClick={dismissDrawer}
        />

        {/* Drawer: always mounted; transform driven by data-open so slide transition fires.
            visibility: hidden when closed keeps it out of the tab order. */}
        <aside
          id="hachi-drawer"
          className="hachi-sidebar-drawer"
          data-open={drawerOpen ? 'true' : 'false'}
          aria-label="Menu"
          onBlur={(e) => {
            // Tabbing out of the drawer closes it, so focus never lands on the page behind.
            const next = e.relatedTarget;
            if (!(next instanceof Node)) return;
            if (!e.currentTarget.contains(next) && next !== menuButtonRef.current) {
              setDrawerOpen(false);
            }
          }}
          style={{
            background: 'var(--hachi-surface)',
            borderRight: 'var(--border)',
            display: 'flex',
            flexDirection: 'column',
            padding: '0 8px 12px',
          }}
        >
          {/* The menu covers the top bar, so it has its own header and close button. */}
          <div className={styles.drawerHead}>
            <span className={styles.drawerMark} role="img" aria-label={label}>
              <HachiMascot state={state} scale={2.5} decor={false} />
            </span>
            <span className={styles.drawerTitle}>hachi</span>
            <RoundIconButton icon="x" label="Close menu" onClick={dismissDrawer} />
          </div>
          <SidebarContents searchRef={searchRef} onNavClick={dismissDrawer} />
        </aside>
      </>
    );
  }

  // Desktop: original fixed sidebar, unchanged
  return (
    <aside
      style={{
        width: '248px',
        flexShrink: 0,
        background: 'var(--hachi-surface)',
        borderRight: 'var(--border)',
        height: '100%',
        display: 'flex',
        flexDirection: 'column',
        padding: '16px',
      }}
    >
      <SidebarContents />
    </aside>
  );
}

import { createRootRoute, Outlet } from '@tanstack/react-router';
import { useEffect, useRef } from 'react';
import { GlobalOverlays, ReconnectingBanner } from '../components/overlays';
import { GovernanceBar } from '../components/shell/GovernanceBar';
import { Sidebar } from '../components/shell/Sidebar';
import { SkipLink } from '../components/shell/SkipLink';
import { TopBarSlotProvider } from '../components/shell/TopBarSlotProvider';
import { SignInGate } from '../features/sign-in/SignInGate';
import { bootstrapLiveData } from '../lib/data/bootstrap';
import { useBodyScrollLock } from '../lib/hooks/useBodyScrollLock';
import { useGatewayHeartbeat } from '../lib/hooks/useGatewayHeartbeat';
import { useIsMobile } from '../lib/hooks/useMediaQuery';
import { useStore } from '../lib/store/store';

const loadAgain = () => void bootstrapLiveData();
// Start over with the token, so nothing on the page is left from before.
const reloadPage = () => window.location.reload();

function RootLayout() {
  const theme = useStore((s) => s.theme);
  const dataMode = useStore((s) => s.dataMode);
  const isMobile = useIsMobile();

  // C5: any page-level overlay (CommandPalette / SetupWizard / KennelConsent / the
  // phone's activity sheet) should
  // lock body scroll and make the app behind it inert. Otherwise the page scrolls
  // behind the scrim, a mouse user can click background controls, and a screen-reader
  // virtual cursor walks straight into the page behind the "modal".
  const anyOverlayOpen = useStore(
    (s) =>
      s.palette.open ||
      s.setup.open ||
      s.kennelConsent !== null ||
      s.kennelBrowseOpen ||
      s.activitySheetOpen,
  );
  useBodyScrollLock(anyOverlayOpen);
  const appRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = appRef.current;
    if (!el) return; // `inert` isn't in this project's React/DOM type defs yet, so set it as a raw property.
    (el as unknown as { inert: boolean }).inert = anyOverlayOpen;
  }, [anyOverlayOpen]);

  useEffect(() => {
    if (theme === 'auto') {
      document.documentElement.removeAttribute('data-theme');
    } else {
      document.documentElement.setAttribute('data-theme', theme);
    }
  }, [theme]);

  // Hydrate eager domains (config, sessions, spend, status) from the gateway on mount.
  // Each loader degrades to seeded fixtures on failure, so this never blanks the UI.
  useEffect(() => {
    if (dataMode === 'live') void bootstrapLiveData();
  }, [dataMode]);
  useGatewayHeartbeat(dataMode === 'live', loadAgain);

  return (
    <SignInGate onSignedIn={reloadPage}>
      <div
        data-theme={theme !== 'auto' ? theme : undefined}
        style={{
          display: 'flex',
          // On mobile the sidebar becomes an off-canvas drawer; the root
          // switches to column layout so the top-bar sits above <main>.
          flexDirection: isMobile ? 'column' : 'row',
          height: '100dvh',
          overflow: 'hidden',
          background: 'var(--hachi-canvas)',
          color: 'var(--hachi-ink)',
          fontFamily: 'var(--font-body)',
          fontSize: '14px',
        }}
      >
        {/* Everything except the overlay layer, made inert while a page-level
            overlay is open so background pointer/keyboard/AT interaction is blocked. */}
        <div
          ref={appRef}
          aria-hidden={anyOverlayOpen || undefined}
          style={{
            display: 'flex',
            flexDirection: isMobile ? 'column' : 'row',
            flex: 1,
            minWidth: 0,
            minHeight: 0,
            overflow: 'hidden',
          }}
        >
          {/* On mobile: Sidebar renders only the top-bar + drawer overlay.
              On desktop: Sidebar renders the fixed left panel. */}
          <SkipLink targetId="hachi-main" />
          <Sidebar />
          <main
            id="hachi-main"
            tabIndex={-1}
            style={{
              flex: 1,
              minWidth: 0,
              // On mobile full height minus the top bar rendered inside Sidebar
              minHeight: 0,
              position: 'relative',
              display: 'flex',
              flexDirection: 'column',
              overflow: 'hidden',
            }}
          >
            <ReconnectingBanner />
            <div style={{ flex: 1, minHeight: 0, overflow: 'auto' }}>
              <Outlet />
            </div>
            <GovernanceBar />
          </main>
        </div>
        <GlobalOverlays />
      </div>
    </SignInGate>
  );
}

export const Route = createRootRoute({
  // The phone top bar's slot is shared by the shell and the page on screen.
  component: () => (
    <TopBarSlotProvider>
      <RootLayout />
    </TopBarSlotProvider>
  ),
});

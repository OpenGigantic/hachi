// BB-639: with a settings file that can't be read, the page showed a provider and caps
// that nobody had chosen.

import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { loadConfig } from '../../lib/data/domains/config';
import { useStore } from '../../lib/store/store';
import { Settings } from './Settings';

const place = vi.hoisted(() => ({ hash: 'models' }));

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
  useLocation: ({ select }: { select: (location: { hash: string }) => string }) => select(place),
}));
vi.mock('../../lib/hooks/useMediaQuery', () => ({ useMediaQuery: () => false }));
vi.mock('../../lib/data/domains/config', () => ({ loadConfig: vi.fn() }));
vi.mock('./components/ProviderSettings', () => ({ default: () => <p>The providers</p> }));
vi.mock('./components/VoiceSettings', () => ({ default: () => <p>The voice</p> }));
vi.mock('./components/sections/GeneralSection', () => ({ default: () => <p>General</p> }));
vi.mock('./components/sections/PermissionsSection', () => ({ default: () => <p>Access</p> }));
vi.mock('./components/sections/SpendSection', () => ({ default: () => <p>The caps</p> }));

const PROBLEM = "Hachi can't use your settings file. /home/ada/settings.toml: line 3";

beforeEach(() => useStore.setState({ settingsProblem: PROBLEM }));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  useStore.setState({ settingsProblem: null });
});

describe('Settings with a file that cannot be read', () => {
  it.each([
    ['models', 'The providers'],
    ['voice', 'The voice'],
    ['spend', 'The caps'],
    ['permissions', 'Access'],
  ])('shows the reason instead of %s', (hash, madeUp) => {
    place.hash = hash;
    render(<Settings />);

    expect(screen.getByRole('alert').textContent).toContain(PROBLEM);
    expect(screen.queryByText(madeUp)).toBeNull();
  });

  it('loads the settings again on request, and shows them once they can be read', () => {
    place.hash = 'models';
    const { rerender } = render(<Settings />);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(loadConfig).toHaveBeenCalledTimes(2);

    useStore.setState({ settingsProblem: null });
    rerender(<Settings />);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByText('The providers')).toBeTruthy();
  });

  it('still shows what does not come from the file', () => {
    place.hash = 'general';
    render(<Settings />);

    expect(screen.getAllByText('General').length).toBeGreaterThan(1);
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

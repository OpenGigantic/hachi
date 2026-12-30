// BB-639: with a settings file that can't be read, the page showed a provider and caps
// that nobody had chosen.

import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { loadConfig } from '../../lib/data/domains/config';
import { useStore } from '../../lib/store/store';
import { SettingsLayout } from './SettingsLayout';

const place = vi.hoisted(() => ({ pathname: '/settings/models' }));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ to, children }: { to: string; children: React.ReactNode }) => (
    <a href={to}>{children}</a>
  ),
  useLocation: ({ select }: { select: (location: { pathname: string }) => string }) =>
    select(place),
}));
vi.mock('../../lib/data/domains/config', () => ({ loadConfig: vi.fn() }));

const PROBLEM = "Hachi can't use your settings file. /home/ada/settings.toml: line 3";

function show(section: string) {
  place.pathname = `/settings/${section}`;
  return render(
    <SettingsLayout>
      <p>The section</p>
    </SettingsLayout>,
  );
}

beforeEach(() => useStore.setState({ settingsProblem: PROBLEM }));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  useStore.setState({ settingsProblem: null });
});

describe('Settings with a file that cannot be read', () => {
  it.each(['models', 'voice', 'spending', 'permissions'])(
    'shows the reason instead of %s',
    (section) => {
      show(section);

      expect(screen.getByRole('alert').textContent).toContain(PROBLEM);
      expect(screen.queryByText('The section')).toBeNull();
    },
  );

  it('loads the settings again on request, and shows them once they can be read', async () => {
    show('models');
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(loadConfig).toHaveBeenCalledTimes(2);

    useStore.setState({ settingsProblem: null });

    expect(await screen.findByText('The section')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('still shows what does not come from the file', () => {
    show('general');

    expect(screen.getByText('The section')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

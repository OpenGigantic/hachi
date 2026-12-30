// The settings: /settings/<section>. Each section has its own route file.

import { createFileRoute, Outlet } from '@tanstack/react-router';
import { SettingsLayout } from '../features/settings/SettingsLayout';

export const Route = createFileRoute('/settings')({
  component: () => (
    <SettingsLayout>
      <Outlet />
    </SettingsLayout>
  ),
});

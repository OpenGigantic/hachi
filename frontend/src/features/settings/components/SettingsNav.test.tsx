import {
  createMemoryHistory,
  createRootRoute,
  createRouter,
  RouterProvider,
} from '@tanstack/react-router';
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { SettingsNav } from './SettingsNav';

const scroll = HTMLElement.prototype.scrollIntoView;

afterEach(() => {
  cleanup();
  HTMLElement.prototype.scrollIntoView = scroll;
});

it('reveals the open section when a direct link opens it on a phone', async () => {
  const reveal = vi.fn();
  HTMLElement.prototype.scrollIntoView = reveal;
  const router = createRouter({
    routeTree: createRootRoute({
      component: () => <SettingsNav activePath="/settings/models" />,
    }),
    history: createMemoryHistory({ initialEntries: ['/settings/models'] }),
  });
  render(<RouterProvider router={router} />);

  const models = await screen.findByRole('link', { name: 'Models', current: 'page' });
  expect(reveal.mock.contexts).toEqual([models]);
  expect(reveal).toHaveBeenCalledWith({ block: 'nearest', inline: 'nearest' });
});

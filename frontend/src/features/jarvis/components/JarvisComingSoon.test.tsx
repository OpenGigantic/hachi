import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { useStore } from '../../../lib/store/store';
import { JarvisComingSoon } from './JarvisComingSoon';
import { SummonJarvisButton } from './SummonJarvisButton';

const { fetchMock } = vi.hoisted(() => ({ fetchMock: vi.fn() }));
vi.mock('../../../lib/ui/platform', () => ({ isMac: () => true }));
vi.stubGlobal('fetch', fetchMock);

afterEach(() => {
  cleanup();
  useStore.setState({ jarvisOpen: false });
});

it('shows a preview of Jarvis when you press Summon Jarvis, and asks nothing of the Mac', () => {
  useStore.setState({ dataMode: 'live', jarvisOpen: false });
  render(
    <>
      <SummonJarvisButton />
      <JarvisComingSoon />
    </>,
  );
  expect(screen.queryByRole('dialog')).toBeNull();

  fireEvent.click(screen.getByRole('button', { name: 'Summon Jarvis, coming soon' }));

  expect(screen.getByRole('dialog', { name: 'Jarvis is coming soon' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: /install/i })).toBeNull();
  expect(fetchMock).not.toHaveBeenCalled();
});

it('closes with its button', () => {
  useStore.setState({ jarvisOpen: true });
  render(<JarvisComingSoon />);

  fireEvent.click(screen.getByRole('button', { name: 'Got it' }));

  expect(screen.queryByRole('dialog')).toBeNull();
});

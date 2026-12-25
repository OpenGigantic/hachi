import '@testing-library/jest-dom/vitest';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { initApprovals, runs } from '../../lib/data/fixtures';
import { useStore } from '../../lib/store/store';
import { ActivityToggle } from './ActivityToggle';

const INITIAL = useStore.getState();

function show(open: boolean, state: Partial<ReturnType<typeof useStore.getState>> = {}) {
  const onToggle = vi.fn();
  useStore.setState({ approvals: [], runs: [], ...state });
  render(<ActivityToggle open={open} onToggle={onToggle} controls="activity" />);
  return onToggle;
}

afterEach(() => {
  cleanup();
  useStore.setState(INITIAL, true);
});

describe('ActivityToggle', () => {
  it('shows what needs you and what is running while the panel is closed', () => {
    const onToggle = show(false, { approvals: initApprovals(), runs: runs.slice(0, 1) });

    const waiting = screen.getByRole('button', { name: '2 need you. Open activity' });
    expect(waiting).toHaveTextContent('2');
    expect(screen.getByRole('button', { name: '1 running. Open activity' })).toHaveTextContent('1');
    fireEvent.click(waiting);
    expect(onToggle).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: 'Activity panel' })).toHaveFocus();
  });

  it('says one approval needs you in the singular', () => {
    show(false, { approvals: initApprovals().slice(0, 1) });

    expect(screen.getByRole('button', { name: '1 needs you. Open activity' })).toBeVisible();
  });

  it('shows only the toggle when nothing is live', () => {
    show(false);

    expect(screen.getAllByRole('button')).toEqual([
      screen.getByRole('button', { name: 'Activity panel' }),
    ]);
    expect(screen.getByRole('button', { name: 'Activity panel' })).toHaveAttribute(
      'aria-expanded',
      'false',
    );
  });

  it('hides the counts while the panel is open, and points the toggle at it', () => {
    const onToggle = show(true, { approvals: initApprovals(), runs: runs.slice(0, 1) });
    const toggle = screen.getByRole('button', { name: 'Activity panel' });

    expect(screen.queryByRole('button', { name: /Open activity/ })).toBeNull();
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(toggle).toHaveAttribute('aria-controls', 'activity');
    fireEvent.click(toggle);
    expect(onToggle).toHaveBeenCalledTimes(1);
  });
});

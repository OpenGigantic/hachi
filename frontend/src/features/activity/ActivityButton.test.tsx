import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { initApprovals } from '../../lib/data/fixtures';
import { useStore } from '../../lib/store/store';
import { ActivityButton } from './ActivityButton';

const INITIAL = useStore.getState();

afterEach(() => {
  cleanup();
  useStore.setState(INITIAL, true);
});

describe('ActivityButton', () => {
  it('counts the decisions waiting on you in its name and its badge', () => {
    const approvals = initApprovals();
    useStore.setState({ approvals });
    render(<ActivityButton open={false} onOpen={() => undefined} controls="sheet" />);

    const button = screen.getByRole('button', { name: `Activity, ${approvals.length} need you` });
    expect(button.textContent).toBe(String(approvals.length));
  });

  it('says "needs" for one decision, and only Activity for none', () => {
    useStore.setState({ approvals: initApprovals().slice(0, 1) });
    const { rerender } = render(
      <ActivityButton open={false} onOpen={() => undefined} controls="sheet" />,
    );
    expect(screen.getByRole('button', { name: 'Activity, 1 needs you' })).toBeTruthy();

    useStore.setState({ approvals: [] });
    rerender(<ActivityButton open={false} onOpen={() => undefined} controls="sheet" />);

    expect(screen.getByRole('button', { name: 'Activity' }).textContent).toBe('');
  });

  it('opens the sheet, and points at it only while it is open', () => {
    const onOpen = vi.fn();
    const { rerender } = render(<ActivityButton open={false} onOpen={onOpen} controls="sheet" />);
    const button = screen.getByRole('button', { name: 'Activity' });
    expect(button.hasAttribute('aria-controls')).toBe(false);

    fireEvent.click(button);
    rerender(<ActivityButton open onOpen={onOpen} controls="sheet" />);

    expect(onOpen).toHaveBeenCalledOnce();
    expect(button.getAttribute('aria-expanded')).toBe('true');
    expect(button.getAttribute('aria-controls')).toBe('sheet');
  });
});

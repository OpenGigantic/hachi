import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { GovernanceBar } from './GovernanceBar';
import { useStore } from '../../lib/store/store';

const INITIAL = useStore.getState();

afterEach(() => {
  cleanup();
  useStore.setState(INITIAL, true);
});

describe('GovernanceBar (BB-273)', () => {
  // The base state colors are for dots and fills. As 12px text on the canvas they
  // measure about 3.1:1 (guarded) and 2.4:1 (open); the -fg tokens hold 4.5:1.
  it.each([
    ['guarded', 'var(--hachi-success-fg)'],
    ['open', 'var(--hachi-working-fg)'],
  ] as const)('writes the %s posture in its text color', (safety, color) => {
    useStore.setState({ safety });
    render(<GovernanceBar />);

    expect(screen.getByText(safety).style.color).toBe(color);
  });
});

describe('GovernanceBar safety notice (BB-1427)', () => {
  it('shows why the safety level differs from the saved one', () => {
    useStore.setState({ safety: 'guarded', safetyNotice: 'Two files name different tiers.' });
    render(<GovernanceBar />);

    expect(screen.getByRole('status').textContent).toBe('Two files name different tiers.');
  });

  it('stays quiet when there is nothing to say', () => {
    useStore.setState({ safetyNotice: null });
    render(<GovernanceBar />);

    expect(screen.queryByRole('status')).toBeNull();
  });
});

describe('GovernanceBar spend', () => {
  // The sidebar's budget widget is the one place that shows today's spend.
  it('leaves the spend amount to the sidebar', () => {
    useStore.setState({ spent: 0.41, budget: 5 });
    render(<GovernanceBar />);

    expect(screen.queryByText('$0.41')).toBeNull();
    expect(screen.queryByRole('progressbar')).toBeNull();
    expect(screen.queryByRole('button')).toBeNull();
  });
});

import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, render, screen, within } from '@testing-library/react';
import { TopBarActions } from './TopBarActions';
import { TopBarSlot } from './TopBarSlot';
import { TopBarSlotProvider } from './TopBarSlotProvider';

afterEach(cleanup);

function Page({ withActions }: { withActions: boolean }) {
  return (
    <TopBarSlotProvider>
      <header>
        <TopBarSlot />
      </header>
      {withActions && (
        <TopBarActions>
          <button type="button">New chat</button>
        </TopBarActions>
      )}
    </TopBarSlotProvider>
  );
}

describe('TopBarActions', () => {
  it("puts a page's buttons in the top bar", () => {
    render(<Page withActions />);

    expect(
      within(screen.getByRole('banner')).getByRole('button', { name: 'New chat' }),
    ).toBeTruthy();
  });

  it('takes them away when the page stops showing them', () => {
    const { rerender } = render(<Page withActions />);

    rerender(<Page withActions={false} />);

    expect(screen.queryByRole('button', { name: 'New chat' })).toBeNull();
  });

  it('shows nothing while there is no top bar', () => {
    render(
      <TopBarSlotProvider>
        <TopBarActions>
          <button type="button">New chat</button>
        </TopBarActions>
      </TopBarSlotProvider>,
    );

    expect(screen.queryByRole('button', { name: 'New chat' })).toBeNull();
  });
});

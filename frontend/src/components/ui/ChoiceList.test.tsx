import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { ChoiceList } from './ChoiceList';

const OPTIONS = [
  { value: 'low', name: 'Low', description: 'The least.' },
  { value: 'middle', name: 'Middle', description: 'Some.' },
  { value: 'high', name: 'High', description: 'The most.' },
];

afterEach(cleanup);

function show() {
  const onChange = vi.fn();
  render(<ChoiceList label="Amount" options={OPTIONS} value="low" onChange={onChange} />);
  return { onChange, group: screen.getByRole('radiogroup', { name: 'Amount' }) };
}

it.each([
  ['ArrowDown', 'Middle'],
  ['ArrowUp', 'High'],
  ['End', 'High'],
  ['Home', 'Low'],
])('moves with %s, and chooses nothing yet', (key, name) => {
  const { onChange, group } = show();

  fireEvent.keyDown(group, { key });

  expect(screen.getByRole('radio', { name: new RegExp(`^${name}`) })).toHaveFocus();
  expect(screen.getByRole('radio', { name: /^Low/ })).toBeChecked();
  expect(onChange).not.toHaveBeenCalled();
});

it('says how to choose the highlighted option, until you leave the list', () => {
  const { onChange, group } = show();
  fireEvent.keyDown(group, { key: 'End' });
  expect(screen.getByRole('status')).toHaveTextContent('Press Enter to choose');

  fireEvent.blur(screen.getByRole('radio', { name: /^High/ }));

  expect(screen.queryByRole('status')).toBeNull();
  fireEvent.keyDown(group, { key: 'Enter' });
  expect(onChange).not.toHaveBeenCalled();
});

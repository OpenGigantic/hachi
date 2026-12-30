import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import type { Skill } from '../../../lib/data/types';
import { useStore } from '../../../lib/store/store';
import { SkillCard } from './SkillCard';

const UNUSED = {
  id: 'reports',
  name: 'Reports',
  icon: 'book',
  desc: 'Writes reports.',
  uses: '2',
  lastUsed: '4 months ago',
  stale: true,
} as Skill;

afterEach(cleanup);

it('does not offer to remove a skill, which the gateway cannot do (BB-1501)', () => {
  useStore.setState({ dataMode: 'live' });

  render(<SkillCard sk={UNUSED} operator={false} />);

  expect(screen.getByText('not used in 90 days')).toBeTruthy();
  expect(screen.queryByRole('button', { name: /remove/i })).toBeNull();
});

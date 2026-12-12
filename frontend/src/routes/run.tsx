// Live run: /run. The page lives in features/run.

import { createFileRoute } from '@tanstack/react-router';
import { LiveRun } from '../features/run/Run';

export const Route = createFileRoute('/run')({
  component: LiveRun,
});

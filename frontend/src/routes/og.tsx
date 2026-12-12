// OG explorer: /og. The page lives in features/og.

import { createFileRoute } from '@tanstack/react-router';
import { OgExplorer } from '../features/og/OgExplorer';

export const Route = createFileRoute('/og')({
  component: OgExplorer,
});

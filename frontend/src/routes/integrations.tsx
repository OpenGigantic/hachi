// Integrations: /integrations. The page lives in features/integrations.

import { createFileRoute } from '@tanstack/react-router';
import { Integrations } from '../features/integrations/Integrations';

export const Route = createFileRoute('/integrations')({
  component: Integrations,
});

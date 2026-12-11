// The library: /skills. The page lives in features/skills.

import { createFileRoute } from '@tanstack/react-router';
import { Skills } from '../features/skills/Skills';

export const Route = createFileRoute('/skills')({
  component: Skills,
});

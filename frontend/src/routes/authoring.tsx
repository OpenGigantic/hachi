// Authoring: /authoring. The page lives in features/authoring.

import { createFileRoute } from '@tanstack/react-router';
import { Authoring } from '../features/authoring/Authoring';

export const Route = createFileRoute('/authoring')({
  component: Authoring,
});

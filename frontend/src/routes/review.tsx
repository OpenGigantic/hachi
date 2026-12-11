// Review: /review. The page lives in features/review.

import { createFileRoute } from '@tanstack/react-router';
import { Review } from '../features/review/Review';

export const Route = createFileRoute('/review')({
  component: Review,
});

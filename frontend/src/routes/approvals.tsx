import { createFileRoute } from '@tanstack/react-router';
import { ApprovalsScreen } from '../features/approvals/components/ApprovalsScreen';

export const Route = createFileRoute('/approvals')({
  component: ApprovalsScreen,
});

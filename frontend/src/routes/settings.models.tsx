import { createFileRoute } from '@tanstack/react-router';
import ProviderSettings from '../features/settings/components/ProviderSettings';

export const Route = createFileRoute('/settings/models')({
  component: ProviderSettings,
});

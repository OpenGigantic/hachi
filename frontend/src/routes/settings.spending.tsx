import { createFileRoute } from '@tanstack/react-router';
import SpendSection from '../features/settings/components/sections/SpendSection';

export const Route = createFileRoute('/settings/spending')({
  component: SpendSection,
});

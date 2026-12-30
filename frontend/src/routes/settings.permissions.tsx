import { createFileRoute } from '@tanstack/react-router';
import PermissionsSection from '../features/settings/components/sections/PermissionsSection';

export const Route = createFileRoute('/settings/permissions')({
  component: PermissionsSection,
});

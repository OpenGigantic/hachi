import { createFileRoute } from '@tanstack/react-router';
import VoiceSettings from '../features/settings/components/VoiceSettings';

export const Route = createFileRoute('/settings/voice')({
  component: VoiceSettings,
});

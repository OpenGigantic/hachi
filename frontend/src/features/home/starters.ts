// The starter tasks on the Home screen's "Start something" card.
// A starter shows while its integration is connected or degraded; a
// `requiredIntegration` of null means it always shows.

export interface HomeStarter {
  label: string;
  icon: string;
  requiredIntegration: string | null;
  prompt: string;
}

export const HOME_STARTERS: readonly HomeStarter[] = [
  {
    label: 'Summarize my inbox',
    icon: 'mail',
    requiredIntegration: 'i1', // Google (Gmail)
    prompt: 'Summarize my inbox and flag anything urgent',
  },
  {
    label: 'Set up a morning briefing',
    icon: 'calendar',
    requiredIntegration: 'i1', // Google (Calendar)
    prompt: 'Every weekday at 8, summarize my inbox and message me the urgent ones',
  },
  {
    label: "Check this week's PRs",
    icon: 'git-branch',
    requiredIntegration: null, // no specific integration required
    prompt: "Summarize this week's pull requests",
  },
];

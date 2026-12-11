// ---- chat starters (prototype renderVals lines 2209–2213) -----------
// Some starters need a connected integration before they are shown

export interface ChatStarter {
  label: string;
  icon: string;
  text: string;
  requiresIntegration?: string; // integration name that must be "connected"
}

export const CHAT_STARTERS: ChatStarter[] = [
  {
    label: 'Summarize my inbox',
    icon: 'mail',
    text: 'Summarize my inbox and flag anything urgent',
    requiresIntegration: 'Google',
  },
  {
    label: 'Draft a reply to Priya',
    icon: 'pencil',
    text: 'Draft a reply to Priya about the Q3 deck',
    requiresIntegration: 'Google',
  },
  {
    label: 'Create a routine',
    icon: 'repeat',
    text: 'Every weekday at 8, summarize my inbox and message me the urgent ones',
  },
];

// ---- chat starters (prototype renderVals lines 2209–2213) -----------
// Some starters need a connected integration before they are shown

export interface ChatStarter {
  label: string;
  icon: string;
  text: string;
  requiresIntegration?: string; // integration name that must be "connected"
}

const ROUTINE_STARTER: ChatStarter = {
  label: 'Create a routine',
  icon: 'repeat',
  text: 'Every weekday at 8, summarize my inbox and message me the urgent ones',
};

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
  ROUTINE_STARTER,
];

/**
 * The welcome's task starters before your first conversation. Connecting your apps
 * sits beside them, and opens setup instead of starting a task.
 */
export const FIRST_VISIT_STARTERS: ChatStarter[] = [
  { label: 'Take a quick tour', icon: 'sparkles', text: 'Give me a quick tour of what you can do' },
  ROUTINE_STARTER,
];

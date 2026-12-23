import type { SafetyLevel } from '../data/types';

export interface SafetyLevelInfo {
  k: SafetyLevel;
  name: string;
  desc: string;
}

/**
 * What each safety level does, for every place that offers the levels.
 *
 * The levels are the gateway's permission tiers under other names: guarded is `sandbox`,
 * standard is `guided`, and open is `unrestricted`. The CLI and the terminal UI describe the
 * same tiers in `src/hachi/core/security/_tier_descriptions.py`.
 */
export const SAFETY_LEVELS: SafetyLevelInfo[] = [
  {
    k: 'guarded',
    name: 'Guarded',
    desc: "Hachi is read-only. It reads your folders, the web, and connected accounts, but can't change files or send messages, and no approval can allow it.",
  },
  {
    k: 'standard',
    name: 'Standard',
    desc: 'Hachi works in your folders and runs safe commands on its own. It asks before other folders and commands, deleting a file, sending an email, and what you turn on under "Ask before…".',
  },
  {
    k: 'open',
    name: 'Open',
    desc: 'Hachi asks only before what you turn on under "Ask before…". For trusted, sandboxed work only.',
  },
];

export interface SettingsSection {
  label: string;
  icon: string;
  /** The address of the section, which a route file in `src/routes` serves. */
  path: `/settings/${string}`;
  group: 'You' | 'Hachi' | 'Advanced';
  /** Whether it shows values from the settings file, so it can't be used without them. */
  needsSettingsFile: boolean;
}

/** Every section of the settings, in the order of the menu. */
export const SETTINGS_SECTIONS = [
  {
    label: 'General',
    icon: 'sliders',
    path: '/settings/general',
    group: 'You',
    needsSettingsFile: false,
  },
  {
    label: 'Voice',
    icon: 'mic',
    path: '/settings/voice',
    group: 'You',
    needsSettingsFile: true,
  },
  {
    label: 'Permissions',
    icon: 'leash',
    path: '/settings/permissions',
    group: 'Hachi',
    needsSettingsFile: true,
  },
  {
    label: 'Models',
    icon: 'sparkles',
    path: '/settings/models',
    group: 'Hachi',
    needsSettingsFile: true,
  },
  {
    label: 'Spending',
    icon: 'dollar',
    path: '/settings/spending',
    group: 'Hachi',
    needsSettingsFile: true,
  },
] as const satisfies readonly SettingsSection[];

/** The id of the part of the settings beside the menu. */
export const SETTINGS_PAGE_ID = 'hachi-settings';

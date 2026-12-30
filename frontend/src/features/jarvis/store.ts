import type { components } from '../../lib/data/schema';

export type JarvisStatus = components['schemas']['JarvisStatusResponse'];
export type JarvisPermissions = components['schemas']['JarvisPermissionsStatus'];
export type JarvisSettingsPane = NonNullable<
  components['schemas']['JarvisPermissionsRequest']['open_settings']
>;
export type JarvisPreviewResult = components['schemas']['JarvisPreviewResponse'];

export interface JarvisSlice {
  jarvisOpen: boolean;
  jarvisStatus: JarvisStatus | null;
}

export const initialJarvisSlice: JarvisSlice = {
  jarvisOpen: false,
  jarvisStatus: null,
};

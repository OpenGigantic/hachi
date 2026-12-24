// SavedProviderNote: what the key step of the setup wizard says about the provider in use.

import styles from './SavedProviderNote.module.css';

/** Say that the saved provider stays, or that its key is missing. */
export function SavedProviderNote({ needsKey }: { needsKey: boolean }) {
  return (
    <p className={styles.note} data-missing={needsKey}>
      {needsKey
        ? 'The key of this provider is missing. Add it in Settings under AI & models, or enter a Claude key here.'
        : 'Hachi keeps using this provider. Leave the field empty unless you want to switch to Claude.'}
    </p>
  );
}

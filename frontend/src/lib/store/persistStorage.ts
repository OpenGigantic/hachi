import { createJSONStorage, type PersistStorage, type StorageValue } from 'zustand/middleware';
import { shallow } from 'zustand/shallow';

/**
 * Return the browser's local storage for `persist`, without the writes that change nothing.
 *
 * `persist` writes at each update of the store, and streamed text updates it many times a second.
 */
export function createPersistStorage<Saved>(): PersistStorage<Saved> | undefined {
  const storage = createJSONStorage<Saved>(() => localStorage);
  if (!storage) return undefined;
  let written: StorageValue<Saved> | undefined;
  return {
    ...storage,
    setItem: (name, value) => {
      if (written && written.version === value.version && shallow(written.state, value.state))
        return;
      storage.setItem(name, value);
      written = value;
    },
  };
}

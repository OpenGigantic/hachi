import { useEffect, useRef, useState } from 'react';

export type Loaded<T> =
  | { status: 'loading' }
  | { status: 'failed' }
  | { status: 'ready'; value: T };

/** Load something once, when the component that shows it appears. */
export function useLoaded<T>(load: () => Promise<T>): Loaded<T> {
  const [state, setState] = useState<Loaded<T>>({ status: 'loading' });
  const loadOnce = useRef(load);

  useEffect(() => {
    let isShown = true;
    loadOnce.current().then(
      (value) => {
        if (isShown) setState({ status: 'ready', value });
      },
      () => {
        if (isShown) setState({ status: 'failed' });
      },
    );
    return () => {
      isShown = false;
    };
  }, []);

  return state;
}

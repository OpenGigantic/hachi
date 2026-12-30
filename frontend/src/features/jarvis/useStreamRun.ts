import { useRef, useState } from 'react';

export interface Failure {
  /** What the program that failed printed; empty when it printed nothing. */
  details: string;
}

interface StreamEvent {
  event: string;
  message?: string;
  error?: string;
}

interface RunState<E> {
  isRunning: boolean;
  /** The latest value of each field that the run has sent, or null before the first event. */
  progress: E | null;
  failure: Failure | null;
}

export interface StreamRun<E> extends RunState<E> {
  /** Resolves to true when the run completed, and to false when it failed or was stopped. */
  start: () => Promise<boolean>;
  stop: () => void;
}

/** Runs `stream` one at a time, until it ends or `stop` is called. */
export function useStreamRun<E extends StreamEvent>(
  stream: (onEvent: (event: E) => void, signal: AbortSignal) => Promise<boolean>,
): StreamRun<E> {
  const [state, setState] = useState<RunState<E>>({
    isRunning: false,
    progress: null,
    failure: null,
  });
  const running = useRef<AbortController | null>(null);

  async function start(): Promise<boolean> {
    if (running.current) return false;
    const controller = new AbortController();
    running.current = controller;
    setState({ isRunning: true, progress: null, failure: null });

    let details = '';
    const isComplete = await stream((event) => {
      if (controller.signal.aborted) return;
      if (event.event === 'error') details = event.message ?? event.error ?? '';
      else setState((prev) => ({ ...prev, progress: { ...prev.progress, ...event } }));
    }, controller.signal);

    if (controller.signal.aborted) return false;
    running.current = null;
    setState({ isRunning: false, progress: null, failure: isComplete ? null : { details } });
    return isComplete;
  }

  function stop() {
    running.current?.abort();
    running.current = null;
    setState({ isRunning: false, progress: null, failure: null });
  }

  return { ...state, start, stop };
}

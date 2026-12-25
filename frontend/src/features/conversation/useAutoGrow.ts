import { type RefObject, useLayoutEffect } from 'react';

/**
 * Size a text box to its text, so it grows as you type.
 * With `maxHeight` in pixels, it stops growing there and scrolls instead.
 */
export function useAutoGrow(
  ref: RefObject<HTMLTextAreaElement>,
  text: string,
  maxHeight?: number,
): void {
  // biome-ignore lint/correctness/useExhaustiveDependencies: the text triggers the resize; the effect measures the box, not the text
  useLayoutEffect(() => {
    const box = ref.current;
    if (!box) return;
    box.style.height = 'auto';
    const height =
      maxHeight === undefined ? box.scrollHeight : Math.min(box.scrollHeight, maxHeight);
    box.style.height = `${height}px`;
  }, [ref, text, maxHeight]);
}

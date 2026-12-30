import { useLayoutEffect } from 'react';

/**
 * Mark the document with `data-chat` while the chat is on the page.
 *
 * Styles outside the chat, such as those of the toasts, select on the mark. `:has()` would do
 * without it, but the browser then checks the rule again at each change in the chat, which
 * takes longer the longer the conversation is.
 */
export function useChatMark(): void {
  useLayoutEffect(() => {
    const { dataset } = document.documentElement;
    dataset.chat = '';
    return () => {
      delete dataset.chat;
    };
  }, []);
}

// usePageScrolled: whether the page under the phone top bar has scrolled, so the bar
// shows its edge only when there is something under it. Pages scroll their own
// containers, so this listens for any scroll inside the page area.

import { useEffect, useRef, useState } from 'react';

/**
 * @param pageId The id of the element that holds the page, such as `hachi-main`.
 * @param path The current page's path; a new page starts at its top.
 */
export function usePageScrolled(pageId: string, path: string): boolean {
  const [scrolled, setScrolled] = useState({ path, isScrolled: false });
  const pathRef = useRef(path);

  useEffect(() => {
    pathRef.current = path;
  }, [path]);

  useEffect(() => {
    function onScroll(e: Event) {
      const el = e.target;
      if (!(el instanceof HTMLElement) || !el.closest(`#${pageId}`)) return;
      // Only a container that scrolls up and down slides content under the bar.
      if (el.scrollHeight <= el.clientHeight) return;
      const next = { path: pathRef.current, isScrolled: el.scrollTop > 0 };
      // The same object means no render. The chat scrolls many times a second as it follows a reply.
      setScrolled((now) =>
        now.path === next.path && now.isScrolled === next.isScrolled ? now : next,
      );
    }
    document.addEventListener('scroll', onScroll, { capture: true, passive: true });
    return () => document.removeEventListener('scroll', onScroll, { capture: true });
  }, [pageId]);

  return scrolled.path === path && scrolled.isScrolled;
}

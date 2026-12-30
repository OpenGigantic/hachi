import { useCallback, useEffect, useRef, useState } from 'react';

/** How far from the end the last message still counts as in view, in pixels. */
const NEAR_END = 96;

/**
 * Keep the end of the transcript in view while it grows, until the reader scrolls up.
 *
 * It watches the size of the content, so everything that makes it longer counts: text, tool
 * calls, and approval requests. The same holds when the composer takes room from it.
 */
export function useFollowOutput(isEmpty: boolean) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const isFollowing = useRef(true);
  const last = useRef({ top: 0, height: 0 });
  const [isAway, setIsAway] = useState(false);

  /** Remember where the reader is, to tell a move of their own from one that the content makes. */
  const settle = useCallback((scroller: HTMLElement) => {
    if (isFollowing.current) scroller.scrollTop = scroller.scrollHeight;
    last.current = { top: scroller.scrollTop, height: scroller.scrollHeight };
    setIsAway(!isFollowing.current && distanceToEnd(scroller) >= NEAR_END);
  }, []);

  useEffect(() => {
    const scroller = scrollRef.current;
    const content = contentRef.current;
    if (!scroller || !content || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => settle(scroller));
    observer.observe(content);
    observer.observe(scroller);
    return () => observer.disconnect();
  }, [settle]);

  const jumpToEnd = useCallback(() => {
    isFollowing.current = true;
    if (!scrollRef.current) return;
    settle(scrollRef.current);
    scrollRef.current.focus();
  }, [settle]);

  useEffect(() => {
    if (!isEmpty) return;
    isFollowing.current = true;
    setIsAway(false);
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
  }, [isEmpty]);

  const onScroll = useCallback(() => {
    const scroller = scrollRef.current;
    if (!scroller) return;
    // Content that shrinks moves the view up too, for example when a request is answered.
    const isSameContent = scroller.scrollHeight === last.current.height;
    const movedUp = last.current.top - scroller.scrollTop;
    // Fonts that arrive move the view by a fraction of a pixel (BB-1470). Steps of a slow scroll
    // are as small, so they add up from the last position.
    if (isSameContent && movedUp > 0 && movedUp <= 1) return;
    if (isSameContent && movedUp > 1) isFollowing.current = false;
    else if (distanceToEnd(scroller) < NEAR_END) isFollowing.current = true;
    last.current = { top: scroller.scrollTop, height: scroller.scrollHeight };
    setIsAway(!isFollowing.current && distanceToEnd(scroller) >= NEAR_END);
  }, []);

  return { scrollRef, contentRef, isAway, onScroll, jumpToEnd };
}

function distanceToEnd({ scrollHeight, scrollTop, clientHeight }: HTMLElement): number {
  return scrollHeight - scrollTop - clientHeight;
}

/** Reveal a selected tab in a scrolling strip without moving keyboard focus. */
export function revealTab(tab: HTMLElement | null): void {
  const reveal = () => tab?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  reveal();
  // The names get another width when the font arrives.
  if (document.fonts.status === 'loading') {
    void document.fonts.ready.then(reveal);
  }
}

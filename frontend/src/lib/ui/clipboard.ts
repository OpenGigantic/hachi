// The Clipboard API is missing on pages that aren't a secure context, such as
// the web UI served over plain http on a LAN address, and blocked in some
// iframes. There the text is copied from a hidden text area instead (BB-352).

function copyWithTextArea(text: string): boolean {
  const previousFocus = document.activeElement;
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.cssText = 'position:fixed;opacity:0;pointer-events:none';
  document.body.appendChild(area);
  area.focus();
  area.select();
  area.setSelectionRange(0, text.length);
  try {
    return document.execCommand('copy');
  } catch {
    return false;
  } finally {
    area.remove();
    // Selecting the text area moved focus to it; give it back so a keyboard
    // user stays on the control they pressed.
    if (previousFocus instanceof HTMLElement) previousFocus.focus();
  }
}

/** Copy `text` to the clipboard, and resolve to whether it worked. */
export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return copyWithTextArea(text);
  }
}

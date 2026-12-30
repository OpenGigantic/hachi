// Find in page, which a browser has and a webview doesn't. The menu calls these functions.
(() => {
  if (window.top !== window) return;
  let host;
  let input;

  const search = (backwards) => {
    if (!input?.value) return;
    // The bar's own text would be a match, and the first one.
    input.blur();
    const found = window.find(input.value, false, backwards, true);
    input.setAttribute('aria-invalid', String(!found));
    input.focus();
  };

  const close = () => {
    host?.remove();
    host = undefined;
  };

  const open = () => {
    if (!host) {
      host = document.createElement('div');
      const root = host.attachShadow({ mode: 'closed' });
      const style = new CSSStyleSheet();
      style.replaceSync(`
        form { align-items: center; background: var(--hachi-surface); border: 1px solid var(--hachi-line);
          border-radius: 8px; box-shadow: 0 4px 16px rgb(0 0 0 / 12%); color: var(--hachi-ink);
          display: flex; font: 13px system-ui; gap: 4px; padding: 6px; position: fixed;
          right: 16px; top: 12px; z-index: 2147483647; }
        input { background: transparent; border: 0; color: inherit; font: inherit; outline: 0;
          padding: 4px 6px; width: 200px; }
        input[aria-invalid="true"] { color: var(--hachi-danger-fg); }
        button { background: transparent; border: 0; border-radius: 6px; color: inherit;
          font: inherit; height: 28px; width: 28px; }
        button:hover, button:focus-visible { background: var(--hachi-cream); }
      `);
      root.adoptedStyleSheets = [style];
      const form = document.createElement('form');
      form.setAttribute('role', 'search');
      input = document.createElement('input');
      input.setAttribute('aria-label', 'Find in page');
      input.placeholder = 'Find in page';
      const button = (label, text, action) => {
        const element = document.createElement('button');
        element.type = 'button';
        element.textContent = text;
        element.setAttribute('aria-label', label);
        element.addEventListener('click', action);
        return element;
      };
      form.append(
        input,
        button('Find previous', '↑', () => search(true)),
        button('Find next', '↓', () => search(false)),
        button('Close', '×', close),
      );
      form.addEventListener('submit', (event) => {
        event.preventDefault();
        search(false);
      });
      form.addEventListener('keydown', (event) => {
        event.stopPropagation();
        if (event.key === 'Escape') close();
      });
      root.append(form);
      document.documentElement.append(host);
    }
    input.focus();
    input.select();
  };

  const api = { open, next: () => search(false), previous: () => search(true) };
  Object.defineProperty(window, 'hachiFind', { value: Object.freeze(api) });
})();

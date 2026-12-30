// Finds and uses parts of the page by role and name, as a person or a screen reader does.
// The critical path uses it in the desktop app, where no test tool can reach the page.
window.inPage = (() => {
  const ROLES = {
    button: 'button, [role=button]',
    checkbox: 'input[type=checkbox]',
    dialog: '[role=dialog], [role=alertdialog]',
    heading: 'h1, h2, h3',
    link: 'a[href], [role=link]',
    listbox: '[role=listbox]',
    menuitem: '[role=menuitem]',
    option: '[role=option]',
    radio: 'input[type=radio], [role=radio]',
    switch: '[role=switch]',
    tab: '[role=tab]',
    textbox: 'textarea, input[type=text], input:not([type]), input[type=search], [role=textbox]',
  };

  const nameOf = (element) => {
    const labelledBy = element.getAttribute('aria-labelledby');
    const name =
      element.getAttribute('aria-label') ??
      (labelledBy && labelledBy.split(' ').map((id) => document.getElementById(id)?.textContent).join(' ')) ??
      element.labels?.[0]?.textContent ??
      element.textContent;
    return (name || '').replace(/\s+/g, ' ').trim();
  };

  const isShown = (element) => element.checkVisibility() && !element.closest('[inert]');

  const find = (role, name) =>
    [...document.querySelectorAll(ROLES[role])].find(
      (element) => isShown(element) && (name === undefined || nameOf(element) === name),
    ) ?? null;

  // The value has to change as React expects it from the keyboard.
  const type = (element, text) => {
    const prototype = element.tagName === 'TEXTAREA' ? HTMLTextAreaElement : HTMLInputElement;
    Object.getOwnPropertyDescriptor(prototype.prototype, 'value').set.call(element, text);
    element.dispatchEvent(new Event('input', { bubbles: true }));
  };

  return {
    has: ([role, name]) => find(role, name) !== null,
    isEnabled: ([role, name]) => find(role, name)?.disabled === false,
    click: ([role, name]) => find(role, name).click(),
    type: ([role, name, text]) => type(find(role, name), text),
    press: ([role, name, key, more = {}]) => {
      const target = role ? find(role, name) : window;
      target.focus?.();
      const options = { key, bubbles: true, cancelable: true, ...more };
      return target.dispatchEvent(new KeyboardEvent('keydown', options));
    },
    attach: (files) => {
      const input = document.querySelector('input[type=file]');
      const transfer = new DataTransfer();
      for (const [name, text, type] of files) transfer.items.add(new File([text], name, { type }));
      input.files = transfer.files;
      input.dispatchEvent(new Event('change', { bubbles: true }));
    },
    text: () => document.getElementById('hachi-main')?.innerText ?? document.body.innerText,
  };
})();

// WKWebView has the Notification API but always refuses it. This one asks macOS instead.
// The app fills in the address of the gateway and the current permission.
(() => {
  if (window.top !== window || location.origin !== __ORIGIN__) return;
  const { invoke } = window.__TAURI_INTERNALS__;
  let permission = __PERMISSION__;
  const shown = new Map();
  let count = 0;

  const refresh = async () => {
    permission = await invoke('notification_permission');
  };

  class Notification extends EventTarget {
    static get permission() {
      return permission;
    }

    static async requestPermission() {
      permission = await invoke('request_notifications');
      return permission;
    }

    #id;
    onclick = null;
    onclose = null;
    onerror = null;
    onshow = null;

    constructor(title, { body = '', tag = '', data = null } = {}) {
      super();
      this.title = String(title);
      this.body = String(body);
      this.tag = String(tag);
      this.data = data;
      count += 1;
      // A later notification with the same tag replaces the earlier one.
      this.#id = this.tag || `untagged-${count}`;
      shown.set(this.#id, () => this.#emit('click'));
      invoke('show_notification', { id: this.#id, title: this.title, body: this.body }).then(
        () => this.#emit('show'),
        () => {
          shown.delete(this.#id);
          this.#emit('error');
        },
      );
    }

    close() {
      shown.delete(this.#id);
      this.#emit('close');
    }

    #emit(type) {
      const event = new Event(type);
      this[`on${type}`]?.(event);
      this.dispatchEvent(event);
    }
  }

  window.addEventListener('hachi:notification-click', ({ detail }) => shown.get(detail)?.());
  // You may have changed the permission in System Settings meanwhile.
  window.addEventListener('focus', refresh);
  Object.defineProperty(window, 'Notification', {
    value: Notification,
    configurable: true,
    writable: true,
  });
})();

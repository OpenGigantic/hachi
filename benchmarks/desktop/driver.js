// Runs inside the web UI and does what the benchmark asks, as a person would with the mouse.
const server = '__SERVER__';
const page = crypto.randomUUID();
const ACTION_TIMEOUT = 30_000;
const PAGE_PAUSE = 1000;

let visibleSince = document.visibilityState === 'visible' ? performance.now() : null;
document.addEventListener('visibilitychange', () => {
  visibleSince = document.visibilityState === 'visible' ? performance.now() : null;
});

// A script's own clicks aren't trusted, so these come from a person who uses the window.
let disturbance = '';
for (const input of ['pointerdown', 'keydown', 'wheel']) {
  addEventListener(input, (event) => (disturbance ||= event.isTrusted ? input : ''), {
    capture: true,
    passive: true,
  });
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const find = (selector) => document.querySelector(selector);

async function until(condition, what) {
  const deadline = performance.now() + ACTION_TIMEOUT;
  while (performance.now() < deadline) {
    const value = condition();
    if (value) return value;
    await sleep(10);
  }
  throw new Error(`waited too long for ${what}`);
}

const isAnswering = () => find('button[aria-label="Stop generating"]');

const actions = {
  look: async () => {},
  visit: async ({ paths }) => {
    for (const path of paths) {
      (await until(() => find(`nav a[href="${path}"]`), path)).click();
      await sleep(PAGE_PAUSE);
    }
  },
  chat: async ({ turns }) => {
    const setText = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    for (let turn = 0; turn < turns; turn++) {
      const field = await until(() => find('textarea'), 'the message field');
      setText.call(field, `Question ${turn}`);
      field.dispatchEvent(new Event('input', { bubbles: true }));
      const send = 'button[aria-label="Send message"]:not(:disabled)';
      (await until(() => find(send), 'the send button')).click();
      await until(isAnswering, 'an answer');
      await until(() => !isAnswering(), 'the end of the answer');
    }
  },
  startConversation: async () => {
    const buttons = () => [...document.querySelectorAll('button')];
    const isNewChat = (button) => button.textContent.trim() === 'New chat';
    (await until(() => buttons().find(isNewChat), 'the New chat button')).click();
    await sleep(PAGE_PAUSE);
  },
};

async function report(error = '') {
  const state = {
    page,
    error: error || (disturbance && `someone used the window (${disturbance})`),
    visible_ms: visibleSince === null ? 0 : performance.now() - visibleSince,
    elements: document.querySelectorAll('*').length,
  };
  await fetch(`${server}/page/report`, {
    method: 'POST',
    body: JSON.stringify(state),
  });
}

await until(() => find('nav a[href="/work"]') && find('textarea'), 'the web UI').then(
  () => report(),
  (error) => report(String(error)),
);
for (;;) {
  const answer = await fetch(`${server}/page/next?page=${page}`);
  if (answer.status === 204) continue;
  const { action, ...options } = await answer.json();
  await actions[action](options).then(
    () => report(),
    (error) => report(String(error)),
  );
}

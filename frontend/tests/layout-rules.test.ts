import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { mediaBlock, phoneBlock, ruleBody, selectorBody, stylesheet } from './module-css';

// Layout guards that jsdom can't measure, read from the stylesheets (see module-css.ts).

it('keeps New chat in the layout beside long session titles', () => {
  const css = stylesheet('../src/features/conversation/Conversation.module.css');
  expect(ruleBody(css, 'newChat')).toMatch(/flex-shrink\s*:\s*0/);
  expect(ruleBody(css, 'newChat')).not.toMatch(/position\s*:\s*absolute/);
  expect(ruleBody(css, 'titleWrap')).toMatch(/min-width\s*:\s*0/);
});

describe('Conversation: the activity card lines up with the header', () => {
  const css = stylesheet('../src/features/conversation/Conversation.module.css');

  it('insets the card from the right exactly as far as the header pads its last control', () => {
    const headerPadding = ruleBody(css, 'header')
      ?.match(/padding\s*:\s*([^;]+);/)?.[1]
      .trim();
    const cardRight = ruleBody(css, 'aside')
      ?.match(/right\s*:\s*([^;]+);/)?.[1]
      .trim();
    expect(headerPadding?.split(/\s+/)[1]).toBe(cardRight);
  });

  it('makes room beside the open card on a wide screen: its width plus a gap each side', () => {
    expect(ruleBody(css, 'aside')).toMatch(/width\s*:\s*var\(--aside-width\)/);
    const wide = mediaBlock(css, '(min-width: 1200px)');
    expect(selectorBody(wide, '.withAside .scrollArea, .withAside .composerSlot')).toMatch(
      /margin-right\s*:\s*calc\(var\(--aside-width\) \+ 2 \* var\(--space-4\)\)/,
    );
  });
});

describe('Toasts: over a chat they stay clear of the message bar', () => {
  const css = stylesheet('../src/components/overlays/ToastHost.module.css');

  it('moves them to the top while the document has the mark of the chat', () => {
    expect(ruleBody(css, 'host')).toMatch(/bottom\s*:\s*calc/);
    const overChat = selectorBody(css, 'html[data-chat] .host');
    expect(overChat).toMatch(/top\s*:\s*calc/);
    expect(overChat).toMatch(/bottom\s*:\s*auto/);
    expect(selectorBody(phoneBlock(css), 'html[data-chat] .host')).toMatch(/top\s*:\s*calc/);
  });

  it('asks nothing about the inside of the page, which is slow in a long chat', () => {
    expect(css).not.toContain(':has(');
  });
});

describe('Mascot: it rests after a few breaths', () => {
  // An animation without an end draws each frame, on every page, for as long as Hachi is open.
  const css = stylesheet('../src/components/brand/HachiMascot.module.css');

  it('breathes a set number of times, and stops while the window is not in use', () => {
    expect(selectorBody(css, '.mascot[data-motion] .sprite')).toMatch(
      /animation\s*:\s*breathe \d+s ease-in-out \d+\s*;/,
    );
    expect(selectorBody(css, '.mascot[data-paused] .sprite')).toMatch(
      /animation-play-state\s*:\s*paused/,
    );
    expect(css).not.toMatch(/blink[^;]*infinite/);
  });
});

describe('Phone: the top bar and the activity sheet line up', () => {
  const bar = selectorBody(phoneBlock(stylesheet('../src/styles/responsive.css')), '.hachi-topbar');
  const button = ruleBody(stylesheet('../src/components/ui/RoundIconButton.module.css'), 'button');
  const panel = stylesheet('../src/features/activity/ActivityPanel.module.css');
  const padding = (body: string | null) => body?.match(/padding\s*:\s*([^;]+);/)?.[1].trim();

  it("puts each round button's circle 16px from the edge of the screen", () => {
    // The bar pads 16px less the button's own padding, which keeps its fill off the edge.
    expect(padding(button)).toBe('calc(var(--space-1) * 1.5)');
    expect(padding(bar)).toBe('0 calc(var(--space-4) - var(--space-1) * 1.5)');
    expect(button).toMatch(/background-clip\s*:\s*content-box/);
  });

  it('centers the wordmark between the buttons on either side', () => {
    // Equal side columns keep the title centered on the screen, whatever each side holds.
    expect(bar).toMatch(/grid-template-columns\s*:\s*1fr auto 1fr/);
    expect(ruleBody(stylesheet('../src/components/shell/TopBarSlot.module.css'), 'slot')).toMatch(
      /justify-self\s*:\s*end/,
    );
  });

  it("takes the page's color and shows its edge only once the page scrolls under it", () => {
    const phone = phoneBlock(stylesheet('../src/styles/responsive.css'));
    expect(bar).toMatch(/background\s*:\s*var\(--hachi-canvas\)/);
    expect(bar).toMatch(/border-bottom\s*:\s*var\(--border-width\) solid transparent/);
    expect(selectorBody(phone, '.hachi-topbar[data-scrolled="true"]')).toMatch(
      /border-bottom-color\s*:\s*var\(--hachi-line\)/,
    );
    // The sheet that covers the bar does the same.
    expect(ruleBody(panel, 'sheet')).toMatch(/background\s*:\s*var\(--hachi-canvas\)/);
    expect(selectorBody(panel, '.sheet .head')).toMatch(/border-bottom-color\s*:\s*transparent/);
    expect(selectorBody(panel, '.sheet .head[data-scrolled="true"]')).toMatch(
      /border-bottom-color\s*:\s*var\(--hachi-line\)/,
    );
  });

  it('gives the sheet a head the height of the top bar, its close button where Activity was', () => {
    const head = selectorBody(panel, '.sheet .head');
    expect(bar).toMatch(/height\s*:\s*var\(--shell-topbar-height\)/);
    expect(head).toMatch(/min-height\s*:\s*var\(--shell-topbar-height\)/);
    // Top and right as the bar pads them; the title keeps the panel's left edge.
    expect(padding(head)).toBe(`${padding(bar)} 0 var(--space-4)`);
  });
});

describe('Panels slide like drawers, all at one pace', () => {
  const pace = /transform var\(--dur-slow\) var\(--ease\)/;

  it('slides the activity card in from the right as the conversation makes room', () => {
    const css = stylesheet('../src/features/conversation/Conversation.module.css');
    expect(ruleBody(css, 'aside')).toMatch(pace);
    expect(selectorBody(css, '.aside[data-shown="false"]')).toMatch(
      /transform\s*:\s*translateX\(calc\(100% \+ var\(--space-4\)\)\)/,
    );
    expect(ruleBody(css, 'scrollArea')).toMatch(/margin-right var\(--dur-slow\) var\(--ease\)/);
    expect(ruleBody(css, 'composerSlot')).toMatch(/margin-right var\(--dur-slow\) var\(--ease\)/);
  });

  it('clips the card while it is off-screen, so the page never scrolls sideways', () => {
    // Off-screen to the right still counts as page width, which drew a scrollbar mid-slide.
    const css = stylesheet('../src/features/conversation/Conversation.module.css');
    expect(ruleBody(css, 'transcript')).toMatch(/overflow-x\s*:\s*clip/);
  });

  it('slides the phone sheet in from the right and the menu in from the left', () => {
    const sheet = stylesheet('../src/features/activity/ActivitySheet.module.css');
    expect(ruleBody(sheet, 'sheet')).toMatch(pace);
    expect(selectorBody(sheet, '.sheet[data-shown="false"]')).toMatch(
      /transform\s*:\s*translateX\(100%\)/,
    );
    const phone = phoneBlock(stylesheet('../src/styles/responsive.css'));
    expect(ruleBody(phone, 'hachi-sidebar-drawer')).toMatch(pace);
    expect(ruleBody(phone, 'hachi-drawer-backdrop')).toMatch(
      /opacity var\(--dur-slow\) var\(--ease\)/,
    );
  });
});

describe('Activity panel: an approval keeps its title on one line (BB-39)', () => {
  // A long request wrapped one word per line when its buttons shared its row.
  it('cuts the request short and gives the decisions their own row', () => {
    const css = stylesheet('../src/features/activity/components/ApprovalItem.module.css');
    expect(ruleBody(css, 'approval')).toMatch(/flex-direction\s*:\s*column/);
    expect(ruleBody(css, 'request')).toMatch(/white-space\s*:\s*nowrap/);
    expect(ruleBody(css, 'request')).toMatch(/text-overflow\s*:\s*ellipsis/);
    expect(ruleBody(css, 'decide')).toMatch(/display\s*:\s*grid/);
  });
});

it("keeps New chat on the top bar's one row on a phone", () => {
  // A phone shows the chat's New chat in the top bar instead of the chat header.
  const bar = selectorBody(phoneBlock(stylesheet('../src/styles/responsive.css')), '.hachi-topbar');
  expect(bar).toMatch(/display\s*:\s*grid/);
  expect(bar).toMatch(/grid-template-columns\s*:\s*1fr auto 1fr/);
  expect(ruleBody(stylesheet('../src/components/ui/RoundIconButton.module.css'), 'button')).toMatch(
    /flex-shrink\s*:\s*0/,
  );
});

it('keeps the empty message bar one line tall on a phone', () => {
  const composer = stylesheet(
    '../src/features/conversation/components/composer/ConversationComposer.module.css',
  );
  expect(selectorBody(composer, '.textarea::placeholder')).toMatch(/white-space\s*:\s*nowrap/);
});

it('never shows a scrollbar inside the message bar (BB-359)', () => {
  // The one-line placeholder is wider than a phone's bar, and a box that scrolls one
  // way scrolls the other too, so a sideways scrollbar showed under it.
  const textarea = ruleBody(
    stylesheet('../src/features/conversation/components/composer/ConversationComposer.module.css'),
    'textarea',
  );
  expect(textarea).toMatch(/overflow-x\s*:\s*hidden/);
  expect(textarea).toMatch(/scrollbar-width\s*:\s*none/);
});

it('keeps the Review count together and lets the subtitle wrap on phones', () => {
  const css = stylesheet('../src/features/review/Review.module.css');
  expect(ruleBody(css, 'turnCount')).toMatch(/white-space\s*:\s*nowrap/);
  expect(ruleBody(phoneBlock(css), 'header')).toMatch(/flex-wrap\s*:\s*wrap/);
});

it('keeps server switches available even when the MCP table is narrow', () => {
  const phone = phoneBlock(stylesheet('../src/styles/responsive.css'));
  expect(selectorBody(phone, '.hachi-mcp-server-row > span:nth-child(n + 2)') ?? '').not.toMatch(
    /display\s*:\s*none/,
  );
  const css = stylesheet('../src/features/integrations/components/McpServerList.module.css');
  expect(ruleBody(css, 'table')).toMatch(/container-type\s*:\s*inline-size/);
  expect(ruleBody(css, 'serverName')).toMatch(/overflow-wrap\s*:\s*anywhere/);
});

describe('Integrations: account cards keep two columns on wide screens (BB-261)', () => {
  // The cards sit in a fixed-width column, so a third grid column at 1440px and up
  // only made each card narrower and wrapped its name and status.
  it('has no wide-screen rule that forces the grid to three columns', () => {
    const css = stylesheet('../src/styles/responsive.css');
    const wide = css.slice(css.indexOf('@media (min-width: 1440px)'));
    expect(css).toContain('@media (min-width: 1440px)');
    expect(wide).not.toContain('.hachi-int-grid');
  });
});

describe('Switch: keyboard focus shows on the track (BB-266)', () => {
  // The real input is visually hidden, so a ring drawn on it is a ring on one pixel.
  it('draws the focus ring on the visible track', () => {
    const css = stylesheet('../src/components/ui/Switch.module.css');
    const ring = selectorBody(css, '.input:focus-visible + .hitArea .track');
    expect(ring).toMatch(/outline\s*:\s*2px solid var\(--hachi-brand\)/);
    expect(ring).toMatch(/outline-offset\s*:/);
  });
});

describe('Run: the leash prompt fits a phone (BB-267)', () => {
  // A grid item's `max-width: 100%` resolves against its track. An auto track grows
  // to the prompt's own 440px, so the cap did nothing and the card ran off the screen.
  it('sizes the overlay track to the screen, not to the prompt', () => {
    const css = stylesheet('../src/features/run/components/RunSurface.module.css');
    expect(selectorBody(css, '.leashOverlay')).toMatch(
      /grid-template-columns\s*:\s*minmax\(0, 1fr\)/,
    );
    expect(selectorBody(css, '.leashPrompt')).toMatch(/max-width\s*:\s*100%/);
  });
});

describe('Reconnecting notice: clear of the phone top bar (BB-270)', () => {
  it('reserves space above the page instead of covering the header (BB-288)', () => {
    const css = stylesheet('../src/components/overlays/ReconnectingBanner.module.css');
    expect(css).not.toMatch(/position\s*:\s*(fixed|absolute)/);
    expect(ruleBody(css, 'pill')).toMatch(/flex-shrink\s*:\s*0/);
  });

  // At the top of a 375px screen the pill sat on the top bar and took the taps
  // meant for the menu button.
  it('sits below the top bar and wraps inside the screen on a phone', () => {
    const css = stylesheet('../src/components/overlays/ReconnectingBanner.module.css');
    const phone = phoneBlock(css);
    const shell = readFileSync(join(import.meta.dirname, '../src/routes/__root.tsx'), 'utf8');
    expect(shell).toMatch(/<Sidebar \/>[\s\S]*<main\b[^>]*>\s*<ReconnectingBanner \/>/);
    expect(ruleBody(phone, 'pill')).toMatch(/max-width\s*:\s*calc\(100% - 2 \* var\(--space-4\)/);
    expect(ruleBody(phone, 'pill')).toMatch(/white-space\s*:\s*normal/);
  });
});

describe('Skill savings bar: the full-cost label holds 4.5:1 on the track (BB-276)', () => {
  // The 11px label sits on the `--hachi-line` track, where muted text is 4.18:1 in
  // light and 4.47:1 in dark.
  it('uses the ink color, not muted', () => {
    const css = stylesheet('../src/features/og/components/SavingsBar.module.css');
    expect(ruleBody(css, 'fullText')).toMatch(/color\s*:\s*var\(--hachi-ink\)\s*;/);
  });
});

describe('Voice settings: the Advanced toggle uses the app font (BB-286)', () => {
  // A button doesn't inherit `font-family`, so the toggle and its summary line
  // rendered in the browser's default sans.
  it('inherits the font family and leaves the size and weight alone', () => {
    const css = stylesheet('../src/features/settings/components/VoiceSettings.module.css');
    const toggle = ruleBody(css, 'advancedToggle') ?? '';
    expect(toggle).toMatch(/font-family\s*:\s*inherit\s*;/);
    expect(toggle).not.toMatch(/(?:^|[\s;])font\s*:/);
  });
});

describe('Voice settings: the status text keeps a full line on a phone (BB-280)', () => {
  // In one row with the icon and the Test voice button, the status text was 103px
  // wide at 375px and wrapped to four lines.
  it('wraps the card and gives the text the width beside the icon', () => {
    const css = stylesheet('../src/features/settings/components/VoiceSettings.module.css');
    const phone = phoneBlock(css);
    expect(ruleBody(phone, 'statusCard')).toMatch(/flex-wrap\s*:\s*wrap\s*;/);
    expect(ruleBody(phone, 'statusText')).toMatch(/flex-basis\s*:\s*calc\(100% - [^)]+\)\s*;/);
  });
});

describe('Leash info band: the dismiss button is a 24px target (BB-282)', () => {
  it('sets a 24px minimum width and height', () => {
    const css = stylesheet('../src/features/approvals/components/LeashInfoBand.module.css');
    const dismiss = ruleBody(css, 'dismiss') ?? '';
    expect(dismiss).toMatch(/min-width\s*:\s*var\(--space-5\)\s*;/);
    expect(dismiss).toMatch(/min-height\s*:\s*var\(--space-5\)\s*;/);
  });
});

describe('Work: a task row keeps its title readable on a phone (BB-279)', () => {
  // The row is one flex line, so at 375px the status pill and the cost left the
  // title a column one word wide.
  it('wraps the row and gives the title the first line', () => {
    const phone = phoneBlock(stylesheet('../src/styles/responsive.css'));
    const row = ruleBody(phone, 'hachi-work-row') ?? '';
    expect(row).toMatch(/flex-wrap\s*:\s*wrap\s*;/);
    expect(row).toMatch(/--hachi-work-title-basis\s*:\s*calc\(100% - var\(--space-8\)\)\s*;/);
  });
});

describe('Authoring: a long code line scrolls instead of being clipped (BB-281)', () => {
  // `.code` hid its overflow, so the scrolling `.view` never had anything to scroll
  // and a long line could not be read at 375px.
  it('lets the line overflow into the scrolling view', () => {
    const line = stylesheet('../src/features/authoring/components/CodeLine.module.css');
    const code = ruleBody(line, 'code') ?? '';
    expect(code).toMatch(/white-space\s*:\s*pre\s*;/);
    expect(code).not.toMatch(/overflow\s*:\s*hidden/);
    const view = ruleBody(
      stylesheet('../src/features/authoring/components/CodeView.module.css'),
      'view',
    );
    expect(view).toMatch(/overflow\s*:\s*auto\s*;/);
    expect(view).toMatch(/display\s*:\s*grid\s*;/);
  });
});

it('Jarvis setup: only the step scrolls, so its buttons stay in view (BB-1493)', () => {
  const css = stylesheet('../src/features/jarvis/components/JarvisSetupLayout.module.css');
  expect(ruleBody(css, 'layout')).toMatch(
    /grid-template-rows\s*:\s*auto auto minmax\(0, 1fr\) auto/,
  );
  expect(ruleBody(css, 'body')).toMatch(/overflow\s*:\s*hidden auto/);
});

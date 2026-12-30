# Web UI cleanup plan

This plan orders the web UI cleanup that the design review of 2026-12-20 found.
It fits under #274 ("Move the web UI into feature folders"), which is part of #238.
It changes no code by itself.
Each step is one pull request unless it says otherwise.

## What the review measured

The numbers are from `frontend/src` at commit `3649646`, with test files left out.

- Type sizes: 20 distinct pixel sizes between 9 and 24, plus ten `em` sizes in `Markdown.tsx`.
  The type tokens define five.
- Corner radii: 18 distinct values between 0 and 18, plus 50% and 999.
  The radius tokens define four.
- Font weights: seven inline uses of 600 or 700.
  The design system allows 400 and 500.
- Inline styles: 652 `style={{` blocks in 56 files.
  `routes/work.tsx` has 162, `routes/integrations.tsx` 139, `routes/memory.tsx` 89, and `SetupWizard.tsx` 52.
- Raw pixel values in CSS: 1,540 lines in 80 stylesheets outside the token files.
  Six settings stylesheets hold 485 of them.
- Tab-like controls: five separate builds.
  They are the Work tabs, the Memory tabs, `SettingsNav`, the OG `ViewToggle`, and the Authoring `ModeToggle`.
- Files over 600 lines: `routes/integrations.tsx` (2,331), `routes/work.tsx` (2,082), `lib/store/store.ts` (1,841), `lib/data/domains/chat.ts` (1,644), `routes/memory.tsx` (1,256), `components/ui/Markdown.tsx` (1,144), `lib/data/domains/integrations.ts` (982), `components/overlays/SetupWizard.tsx` (957), and `lib/data/fixtures.ts` (671).

## Decisions already made

- The web app sets most interface text at 14px, and 16px stays the body size for prose.
- A layer that floats above the page may carry one soft shadow.
- The pixel dog is the mascot inside the web app.
- Today's spend shows in the sidebar's budget widget only.

## Rules for every step

- No visual change unless the step lists it.
  Compare screenshots at 1280x800 and 375x812, in light and dark, before and after.
- Move tests with the code they cover, and don't rewrite them in the same pull request.
- A file over 600 lines only shrinks.
- Run `uv run python scripts/preflight.py` and report the real counts.

## Order of work

### 1. Agree the scales and add the missing tokens

This step needs a maintainer decision before any code moves, because every later step maps values onto it.

- Type: add tokens for the sizes the app uses on purpose.
  The proposal is 11 (micro labels), 12 (meta), 13 (small), 14 (interface), 16 (prose), 18 (card titles), 24 (page headings), and 38 (display).
  Sizes between two steps round to the nearer one, so 12.5 becomes 12 or 13 case by case.
- Radius: keep `sm` 6, `md` 10, `lg` 16, and `pill`, and add `xs` 4 for chips and code.
  Values of 8 and 9 become `md`, and 12 to 18 become `lg`.
- Shadow: add one `--shadow-overlay` token for dialogs, the command palette, and notices.
- Touch target: add one token for the 44px minimum, which `Switch.module.css` and `responsive.css` now each spell as a `calc`.

Visual change: none in this step.

### 2. Add ratchets so the numbers only go down

Add two per-file baselines to `scripts/check_standard.py`: inline `style={{` blocks in each `.tsx` file, and raw pixel lines in each stylesheet.
#238 already asks for baselines per file path, so one file getting worse is caught.

### 3. Build the shared tab controls

Add `Tabs` and `SegmentedControl` to `components/ui`, with roles, arrow-key movement, and one selected style.
Move the Work and Memory tabs to `Tabs`, and the OG `ViewToggle` and Authoring `ModeToggle` to `SegmentedControl`.
`SettingsNav` is a list of links in the style of the redesigned sidebar, so it isn't one of them.

Visual change: the four controls look the same as each other afterward.

### 4. Move the shell's styles into stylesheets

`Sidebar.tsx`, `GovernanceBar.tsx`, `BudgetWidget.tsx`, `NavItem.tsx`, and `routes/__root.tsx` hold 38 inline blocks.
They are on every screen, so they come first.
In the same pull request, add one hook in `lib/hooks` for the on watch, working, and blocked status, and use it in both `Home.tsx` and `Sidebar.tsx`.
The two derive it separately today, and they differ on whether a streaming reply counts as working.

### 5. Move the work screen into `features/work`

`routes/work.tsx` is 2,082 lines with 162 inline blocks.
Split it over three pull requests: the task list and its rows, the Spend tab, and the detail panel.
Give the status pill and the cost their own class names, so the phone rules in `responsive.css` stop depending on child order.
A fourth pull request puts the selected tab in the URL, so a reload and the back button keep it.

### 6. Move the integrations screen into `features/integrations`

`routes/integrations.tsx` is 2,331 lines with 139 inline blocks, and `lib/data/domains/integrations.ts` is 982 lines.
Split it over three pull requests: the account cards, the MCP server table, and the Add MCP server dialog.
`features/integrations/mcpForm.ts` already exists.
Fix the MCP table header that overlaps at about 1000px wide in the table's pull request.

### 7. Move the memory screen into `features/memory`

`routes/memory.tsx` is 1,256 lines with 89 inline blocks.
One or two pull requests.

### 8. Move the overlays' styles into stylesheets

`SetupWizard.tsx` (957 lines, 52 inline blocks), `KennelConsent.tsx` (26), `LeashPrompt.tsx` (25), and `CommandPalette.tsx` (7).
`SetupWizard.tsx` also needs splitting by step.

### 9. Split `Markdown.tsx`

It is 1,144 lines, with 23 inline blocks and its own `em` type sizes.
Map its headings to the type tokens and move the renderers into separate files.

### 10. Replace raw pixel values in the existing stylesheets

Work through the 80 stylesheets one feature at a time, settings first.
This is mechanical once step 1 has landed, and the ratchet from step 2 shows progress.

## Not in this plan

`lib/store/store.ts` and `lib/data/domains/chat.ts` are over the limit but are data code, not styling.
They stay with #274's own steps.

## Small fixes the review left open

These are defects, not cleanup, and each can ship by itself with a regression test.

- Several controls are under the 44px touch target on a phone.
- `AddProviderDialog.tsx` still renders a literal "×" for its close button.
- `ProviderSettings.tsx` writes status text in the base state colors instead of the `-fg` tokens.
- A 500 with a body that isn't JSON still shows the raw request line.
- The toast that says Hachi stayed put and is resting reads oddly out of context.
- "operator view" in the sidebar and "Operator mode" in Settings name the same switch.

## Product calls still open

- Whether a pending approval should decline itself when its timer runs out.
- Whether the leash prompt on the run screen should block the page as a modal.
- Where standing grants are listed and revoked.
- Whether Spend belongs under Work or under Settings.

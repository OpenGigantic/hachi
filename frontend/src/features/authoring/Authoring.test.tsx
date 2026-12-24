import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useStore } from '../../lib/store/store';
import type { AuthTarget, DiffLine } from '../../lib/data/types';
import { Authoring } from './Authoring';

// Pins what the Authoring screen shows and does, so moving it into its own
// components can't change it.

const data = vi.hoisted(() => ({
  loadAuthoring: vi.fn(),
  loadAuthoringSource: vi.fn(),
  applyAuthoring: vi.fn(),
  revertAuthoring: vi.fn(),
  generateAuthoring: vi.fn(),
  saveAuthoringSource: vi.fn(),
}));
vi.mock('../../lib/data/domains/authoring', () => data);

const INITIAL = useStore.getState();

const TARGETS: AuthTarget[] = [
  { name: 'brain-core.og', path: 'brain-core.og', kind: 'brain', dirty: false },
  { name: 'deep_research.og', path: 'deep_research.og', kind: 'skill', dirty: true },
  { name: 'config.toml', path: 'config.toml', kind: 'config', dirty: false },
];

const SOURCE: DiffLine[] = [
  ['', 'node deep_research'],
  ['', '  budget: dense=8 full=4'],
  ['', '  cite: "always" @memory'],
];

const DIFF: DiffLine[] = [
  ['', 'node deep_research'],
  ['del', '  budget: dense=8 full=4'],
  ['add', '  budget: dense=12 full=6'],
  ['add', '  strategy: adaptive'],
];

const rejectPatch = vi.fn();

/** A promise the test settles by hand, to see the screen while a call is in flight. */
function deferred<T>() {
  let resolve: (value: T) => void = () => undefined;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

function show(state: Partial<ReturnType<typeof useStore.getState>> = {}) {
  useStore.setState({
    authTargets: TARGETS,
    authSource: SOURCE,
    authSel: 'deep_research.og',
    authMode: 'diff',
    authAppliedTarget: null,
    rejectPatch,
    ...state,
  });
  return render(<Authoring />);
}

/** The code viewer's rows as "gutter|code", found from the first line's `node` keyword. */
function viewerRows(): string[] {
  const rows = screen.getAllByText('node')[0].parentElement?.parentElement?.parentElement;
  if (!rows) throw new Error('no code viewer');
  return [...rows.children].map(
    (row) => `${row.children[0].textContent}|${row.children[2].textContent}`,
  );
}

function typePrompt(value: string) {
  fireEvent.change(screen.getByLabelText('Describe the change you want'), {
    target: { value },
  });
}

beforeEach(() => {
  for (const fn of Object.values(data)) fn.mockReset();
  data.loadAuthoring.mockResolvedValue(undefined);
  data.loadAuthoringSource.mockResolvedValue({ source: '', diff: [] });
  data.generateAuthoring.mockResolvedValue({ diff: DIFF });
  data.applyAuthoring.mockResolvedValue(true);
  data.revertAuthoring.mockResolvedValue(undefined);
  data.saveAuthoringSource.mockResolvedValue({ ok: true });
  rejectPatch.mockClear();
});

afterEach(() => {
  cleanup();
  useStore.setState(INITIAL, true);
});

describe('Authoring page', () => {
  it('shows the heading, the .og explainer, and the lead copy', () => {
    show();
    expect(screen.getByRole('heading', { level: 1, name: 'Authoring' })).toBeTruthy();
    expect(screen.getByText('Edit skills and configuration')).toBeTruthy();
    expect(screen.getByRole('note', { name: 'ObjectGraph explainer' }).textContent).toContain(
      '3-pass reading lets Hachi check the index and summary before loading the full skill.',
    );
    expect(
      screen.getByText('Generate a patch, review the diff, then choose whether to apply it.'),
    ).toBeTruthy();
  });

  it('shows an empty state and no editor when there are no targets', () => {
    show({ authTargets: [] });
    expect(screen.getByText('No .og targets found')).toBeTruthy();
    expect(
      screen.getByText(
        'Connect to a running Hachi gateway to load your brain, skill, and config targets.',
      ),
    ).toBeTruthy();
    expect(screen.queryByText('Targets')).toBeNull();
    expect(screen.queryByText('Generate patch')).toBeNull();
  });
});

describe('Authoring loading', () => {
  it('loads the targets once on mount', async () => {
    show();
    await waitFor(() => expect(data.loadAuthoring).toHaveBeenCalledTimes(1));
  });

  it('selects the first target when the selection is not among the loaded ones', async () => {
    show({ authSel: 'gone.og' });
    await waitFor(() => expect(useStore.getState().authSel).toBe('brain-core.og'));
  });

  it('keeps a selection that is among the loaded targets', async () => {
    show({ authSel: 'config.toml' });
    await waitFor(() => expect(data.loadAuthoring).toHaveBeenCalled());
    await act(async () => undefined);
    expect(useStore.getState().authSel).toBe('config.toml');
  });

  it('leaves the selection alone when no targets loaded', async () => {
    show({ authTargets: [], authSel: 'gone.og' });
    await waitFor(() => expect(data.loadAuthoring).toHaveBeenCalled());
    await act(async () => undefined);
    expect(useStore.getState().authSel).toBe('gone.og');
  });

  it('asks for no source before it knows a target (BB-451)', async () => {
    data.loadAuthoring.mockReturnValue(new Promise(() => undefined));
    render(<Authoring />);
    await act(async () => undefined);
    expect(data.loadAuthoringSource).not.toHaveBeenCalled();
  });

  it("fetches the selected target's source", async () => {
    show();
    await waitFor(() => expect(data.loadAuthoringSource).toHaveBeenCalledWith('deep_research.og'));
  });

  it('does not fetch a selection that is not among the targets', async () => {
    data.loadAuthoring.mockReturnValue(new Promise(() => undefined));
    show({ authSel: 'gone.og' });
    await act(async () => undefined);
    expect(data.loadAuthoringSource).not.toHaveBeenCalled();
  });

  it('shows a source fetch error in the viewer', async () => {
    data.loadAuthoringSource.mockResolvedValue({ source: '', diff: [], fetchError: 'boom 404' });
    show();
    expect(await screen.findByText('boom 404')).toBeTruthy();
    expect(screen.queryByText('node')).toBeNull();
  });
});

describe('Authoring targets list', () => {
  it('lists every target and marks the selected one', () => {
    show();
    const list = screen.getByText('Targets').parentElement;
    if (!list) throw new Error('no list');
    const rows = within(list).getAllByRole('button');
    expect(rows.map((r) => r.textContent)).toEqual(TARGETS.map((t) => t.name));
    expect(rows.map((r) => r.getAttribute('aria-current'))).toEqual([null, 'true', null]);
  });

  it('marks only the dirty targets with a dot', () => {
    show();
    const row = (name: string) => screen.getByRole('button', { name });
    expect(row('deep_research.og').children).toHaveLength(3);
    expect(row('brain-core.og').children).toHaveLength(2);
  });

  it('selects a target on click, Enter, and Space', () => {
    show();
    fireEvent.click(screen.getByRole('button', { name: 'brain-core.og' }));
    expect(useStore.getState().authSel).toBe('brain-core.og');
    fireEvent.keyDown(screen.getByRole('button', { name: 'config.toml' }), { key: 'Enter' });
    expect(useStore.getState().authSel).toBe('config.toml');
    fireEvent.keyDown(screen.getByRole('button', { name: 'deep_research.og' }), { key: ' ' });
    expect(useStore.getState().authSel).toBe('deep_research.og');
    fireEvent.keyDown(screen.getByRole('button', { name: 'brain-core.og' }), { key: 'a' });
    expect(useStore.getState().authSel).toBe('deep_research.og');
  });
});

describe('Authoring viewer', () => {
  it('shows the source with line numbers and highlights keywords, strings, and references', () => {
    show();
    expect(screen.getAllByText('deep_research.og').length).toBeGreaterThanOrEqual(2);
    expect(viewerRows()).toEqual([
      '1|node deep_research',
      '2|  budget: dense=8 full=4',
      '3|  cite: "always" @memory',
    ]);
    for (const token of ['budget', 'cite', '"always"', '@memory']) {
      expect(screen.getByText(token).tagName).toBe('SPAN');
    }
  });

  it('asks you to pick a target when there is no source', () => {
    show({ authSource: [] });
    expect(screen.getByText('Select a target to view its source.')).toBeTruthy();
  });

  it('exposes the active viewer mode through the pressed state (BB-225)', () => {
    show();
    expect(screen.getByRole('button', { name: 'Diff', pressed: true })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Source', pressed: false })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Source' }));
    expect(screen.getByRole('button', { name: 'Diff', pressed: false })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Source', pressed: true })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Diff' }));
    expect(screen.getByRole('button', { name: 'Diff', pressed: true })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Source', pressed: false })).toBeTruthy();
  });

  it('switches between diff and source mode', () => {
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Source' }));
    expect(useStore.getState().authMode).toBe('source');
    fireEvent.click(screen.getByRole('button', { name: 'Diff' }));
    expect(useStore.getState().authMode).toBe('diff');
  });

  it('explains each mode in its tooltip', () => {
    show();
    expect(screen.getByRole('button', { name: 'Diff' }).getAttribute('title')).toBe(
      'Show unified diff: added lines (+) and removed lines (−) against the current saved state',
    );
    expect(screen.getByRole('button', { name: 'Source' }).getAttribute('title')).toBe(
      'Show the resulting file after the patch is applied. Deleted lines are hidden',
    );
  });
});

describe('Authoring manual edit', () => {
  it('opens the editor seeded with the source and hides the mode toggle', () => {
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    const editor = screen.getByLabelText('Source editor') as HTMLTextAreaElement;
    expect(editor.value).toBe(SOURCE.map((l) => l[1]).join('\n'));
    expect(screen.queryByRole('button', { name: 'Diff' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull();
  });

  it('cancels back to the read-only view', () => {
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByLabelText('Source editor')).toBeNull();
    expect(screen.getByRole('button', { name: 'Edit' })).toBeTruthy();
  });

  it('saves the edited text and closes the editor', async () => {
    const save = deferred<{ ok: boolean }>();
    data.saveAuthoringSource.mockReturnValue(save.promise);
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    fireEvent.change(screen.getByLabelText('Source editor'), { target: { value: 'node x' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(data.saveAuthoringSource).toHaveBeenCalledWith(
      'deep_research.og',
      'node x',
      SOURCE.map((l) => l[1]).join('\n'),
    );
    const saving = screen.getByRole('button', { name: 'Saving…' }) as HTMLButtonElement;
    expect(saving.disabled).toBe(true);
    await act(async () => save.resolve({ ok: true }));
    expect(screen.queryByLabelText('Source editor')).toBeNull();
  });

  it('saves with the text it opened with after the source reloaded (BB-763)', async () => {
    data.saveAuthoringSource.mockResolvedValue({ ok: false, message: 'This file changed.' });
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    act(() => useStore.setState({ authSource: [['', 'node changed meanwhile']] }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('This file changed.');
    expect(data.saveAuthoringSource.mock.lastCall?.[2]).toBe(SOURCE.map((l) => l[1]).join('\n'));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    const editor = screen.getByLabelText('Source editor') as HTMLTextAreaElement;
    expect(editor.value).toBe('node changed meanwhile');
  });

  it('goes on from a text that was saved although a chat kept the old one', async () => {
    data.saveAuthoringSource.mockResolvedValue({ ok: false, message: 'Again.', isSaved: true });
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    const editor = screen.getByLabelText('Source editor');
    fireEvent.change(editor, { target: { value: 'first' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('Again.');
    fireEvent.change(editor, { target: { value: 'second' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await vi.waitFor(() => expect(data.saveAuthoringSource).toHaveBeenCalledTimes(2));
    expect(data.saveAuthoringSource.mock.lastCall?.slice(1)).toEqual(['second', 'first']);
  });

  it('shows a save error you can dismiss, and stays in the editor', async () => {
    data.saveAuthoringSource.mockResolvedValue({ ok: false, message: 'does not parse' });
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    const message = await screen.findByText('does not parse');
    expect(screen.getByLabelText('Source editor')).toBeTruthy();
    const dismiss = message.parentElement?.querySelector('button');
    if (!dismiss) throw new Error('no dismiss button');
    fireEvent.click(dismiss);
    expect(screen.queryByText('does not parse')).toBeNull();
  });

  it('falls back to a generic message when the save fails without one', async () => {
    data.saveAuthoringSource.mockResolvedValue({ ok: false });
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Save failed.')).toBeTruthy();
  });

  it('disables Edit with no selection', () => {
    show({ authSel: '' });
    const edit = screen.getByRole('button', { name: 'Edit' }) as HTMLButtonElement;
    expect(edit.disabled).toBe(true);
  });

  it('closes the editor when the selection changes', () => {
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    fireEvent.click(screen.getByRole('button', { name: 'brain-core.og' }));
    expect(screen.queryByLabelText('Source editor')).toBeNull();
  });
});

describe('Authoring generate patch', () => {
  it('enables Generate only once you type a prompt', () => {
    show();
    const generate = () => screen.getByRole('button', { name: 'Generate' }) as HTMLButtonElement;
    expect(generate().disabled).toBe(true);
    typePrompt('   ');
    expect(generate().disabled).toBe(true);
    typePrompt('raise the budget');
    expect(generate().disabled).toBe(false);
  });

  it('generates a patch and shows it as a diff with a summary', async () => {
    show();
    typePrompt('  raise the budget  ');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    expect(data.generateAuthoring).toHaveBeenCalledWith('deep_research.og', 'raise the budget');
    expect(await screen.findByText('+2 −1 lines · deep_research.og')).toBeTruthy();
    expect(viewerRows()).toEqual([
      '1|node deep_research',
      '−|  budget: dense=8 full=4',
      '+|  budget: dense=12 full=6',
      '+|  strategy: adaptive',
    ]);
    expect(screen.getByRole('button', { name: 'Reject' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Apply patch' })).toBeTruthy();
  });

  it('hides deleted lines and numbers every line in source mode', async () => {
    show({ authMode: 'source' });
    typePrompt('raise the budget');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    await screen.findByText('+2 −1 lines · deep_research.og');
    expect(viewerRows()).toEqual([
      '1|node deep_research',
      '2|  budget: dense=12 full=6',
      '3|  strategy: adaptive',
    ]);
  });

  it('generates on Enter but not on Shift+Enter or during composition', () => {
    show();
    typePrompt('raise the budget');
    const input = screen.getByLabelText('Describe the change you want');
    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true });
    expect(data.generateAuthoring).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: 'Enter', isComposing: true });
    expect(data.generateAuthoring).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(data.generateAuthoring).toHaveBeenCalledTimes(1);
  });

  it('shows that it is generating and ignores a second click', async () => {
    const gen = deferred<{ diff: DiffLine[] }>();
    data.generateAuthoring.mockReturnValue(gen.promise);
    show({ authSource: [] });
    typePrompt('raise the budget');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    const busy = screen.getByRole('button', { name: 'Generating…' }) as HTMLButtonElement;
    expect(busy.disabled).toBe(true);
    expect(screen.getAllByText('Generating…')).toHaveLength(2);
    fireEvent.keyDown(screen.getByLabelText('Describe the change you want'), { key: 'Enter' });
    expect(data.generateAuthoring).toHaveBeenCalledTimes(1);
    await act(async () => gen.resolve({ diff: DIFF }));
    expect(screen.getByRole('button', { name: 'Generate' })).toBeTruthy();
  });

  it('shows a generate error you can dismiss', async () => {
    data.generateAuthoring.mockResolvedValue({ diff: [], error: 'no API key' });
    show();
    typePrompt('raise the budget');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    const banner = (await screen.findByText('no API key')).closest('div');
    if (!banner) throw new Error('no banner');
    expect(screen.queryByRole('button', { name: 'Apply patch' })).toBeNull();
    fireEvent.click(within(banner).getByRole('button'));
    expect(screen.queryByText('no API key')).toBeNull();
  });

  it('rejects a patch: tells the store and drops the diff', async () => {
    show();
    typePrompt('raise the budget');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Reject' }));
    expect(rejectPatch).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('+2 −1 lines · deep_research.og')).toBeNull();
    expect(viewerRows()[1]).toBe('2|  budget: dense=8 full=4');
  });

  it('applies a patch for the selected target, then drops the diff', async () => {
    show();
    typePrompt('raise the budget');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Apply patch' }));
    expect(data.applyAuthoring).toHaveBeenCalledWith('deep_research.og');
    await waitFor(() => expect(screen.queryByText('+2 −1 lines · deep_research.og')).toBeNull());
  });

  it('clears the prompt and the patch when the selection changes', async () => {
    show();
    typePrompt('raise the budget');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    await screen.findByText('+2 −1 lines · deep_research.og');
    fireEvent.click(screen.getByRole('button', { name: 'brain-core.og' }));
    const input = screen.getByLabelText('Describe the change you want') as HTMLInputElement;
    expect(input.value).toBe('');
    expect(screen.queryByRole('button', { name: 'Apply patch' })).toBeNull();
  });
});

// BB-203: the gateway keeps the proposal when applying it fails, so the screen
// must keep the patch too, or there is nothing to retry.
describe('Authoring apply failure (BB-203)', () => {
  it('keeps the patch when applying it fails, so you can retry', async () => {
    data.applyAuthoring.mockResolvedValue(false);
    show();
    typePrompt('raise the budget');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Apply patch' }));
    await act(async () => undefined);
    expect(screen.getByText('+2 −1 lines · deep_research.og')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Apply patch' }));
    expect(data.applyAuthoring).toHaveBeenCalledTimes(2);
  });
});

// BB-206: the dismiss buttons hold only an icon, which screen readers skip, so they
// need a name of their own.
describe('Authoring dismiss buttons (BB-206)', () => {
  it('names the button that dismisses a save error', async () => {
    data.saveAuthoringSource.mockResolvedValue({ ok: false, message: 'does not parse' });
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('does not parse');
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByText('does not parse')).toBeNull();
  });

  it('names the button that dismisses a generate error', async () => {
    data.generateAuthoring.mockResolvedValue({ diff: [], error: 'no API key' });
    show();
    typePrompt('raise the budget');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    await screen.findByText('no API key');
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByText('no API key')).toBeNull();
  });
});

describe('Authoring applied patch', () => {
  it('shows the applied badge, Revert, and where it was written', () => {
    show({ authAppliedTarget: 'deep_research.og' });
    expect(screen.getByText('applied')).toBeTruthy();
    expect(
      screen.getByText('Written to ~/.hachi/skills/deep_research.og · skill re-indexed'),
    ).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Apply patch' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Revert' }));
    expect(data.revertAuthoring).toHaveBeenCalledWith('deep_research.og');
  });

  it('shows nothing applied for a different target', () => {
    show({ authAppliedTarget: 'brain-core.og' });
    expect(screen.queryByText('applied')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Revert' })).toBeNull();
  });
});

// BB-202: a response that arrives after you pick another target belongs to the
// target you left, so the screen must not show it, or Apply would act on the
// new target with the old target's diff on screen.
describe('Authoring after you switch targets (BB-202)', () => {
  it('drops a patch generated for the target you left', async () => {
    const gen = deferred<{ diff: DiffLine[] }>();
    data.generateAuthoring.mockReturnValue(gen.promise);
    show();
    typePrompt('raise the budget');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    fireEvent.click(screen.getByRole('button', { name: 'brain-core.og' }));
    await act(async () => gen.resolve({ diff: DIFF }));
    expect(screen.queryByText(/lines · brain-core\.og/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Apply patch' })).toBeNull();
    expect(viewerRows()[1]).toBe('2|  budget: dense=8 full=4');
  });

  it('does not keep Generate busy for the target you switched to', () => {
    data.generateAuthoring.mockReturnValue(new Promise(() => undefined));
    show();
    typePrompt('raise the budget');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    fireEvent.click(screen.getByRole('button', { name: 'brain-core.og' }));
    expect(screen.queryByRole('button', { name: 'Generating…' })).toBeNull();
    typePrompt('add a tool');
    const generate = screen.getByRole('button', { name: 'Generate' }) as HTMLButtonElement;
    expect(generate.disabled).toBe(false);
  });

  it('drops a generate error for the target you left', async () => {
    const gen = deferred<{ diff: DiffLine[]; error?: string }>();
    data.generateAuthoring.mockReturnValue(gen.promise);
    show();
    typePrompt('raise the budget');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    fireEvent.click(screen.getByRole('button', { name: 'brain-core.og' }));
    await act(async () => gen.resolve({ diff: [], error: 'no API key' }));
    expect(screen.queryByText('no API key')).toBeNull();
  });

  it('drops a source error for the target you left', async () => {
    const slow = deferred<{ source: string; diff: DiffLine[]; fetchError?: string }>();
    data.loadAuthoringSource.mockImplementation((name: string) =>
      name === 'deep_research.og' ? slow.promise : Promise.resolve({ source: '', diff: [] }),
    );
    show();
    await waitFor(() => expect(data.loadAuthoringSource).toHaveBeenCalledWith('deep_research.og'));
    fireEvent.click(screen.getByRole('button', { name: 'brain-core.og' }));
    await act(async () => slow.resolve({ source: '', diff: [], fetchError: 'timed out' }));
    expect(screen.queryByText('timed out')).toBeNull();
  });

  it("keeps the new target's patch when an apply for the old one finishes", async () => {
    const applying = deferred<boolean>();
    data.applyAuthoring.mockReturnValue(applying.promise);
    show();
    typePrompt('raise the budget');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Apply patch' }));
    fireEvent.click(screen.getByRole('button', { name: 'brain-core.og' }));
    typePrompt('add a tool');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    await screen.findByText('+2 −1 lines · brain-core.og');
    await act(async () => applying.resolve(true));
    expect(screen.getByText('+2 −1 lines · brain-core.og')).toBeTruthy();
  });
});

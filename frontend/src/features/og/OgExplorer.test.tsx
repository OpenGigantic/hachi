import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { useStore } from '../../lib/store/store';
import type { OgNode } from '../../lib/data/types';
import { EMPTY_VALUE } from '../../lib/ui/format';
import { OgExplorer } from './OgExplorer';

// Pins what the OG explorer shows and does, so moving it into its own
// components can't change it.

const data = vi.hoisted(() => ({ loadOg: vi.fn() }));
vi.mock('../../lib/data/domains/og', () => data);

const INITIAL = useStore.getState();

function node(
  id: string,
  kind: OgNode['kind'],
  index: number,
  dense: number,
  full: number,
  deps: string[] = [],
): OgNode {
  return { id, name: `${id}.og`, kind, index, dense, full, deps };
}

// brain -> three skills -> three leaves, plus a leaf nothing connects to.
const NODES: OgNode[] = [
  node('brain', 'root', 12, 140, 2140, ['deep_research', 'code_review', 'git_sync']),
  node('deep_research', 'skill', 38, 410, 1980, ['web_search', 'summarize']),
  node('code_review', 'skill', 34, 360, 1720, ['git_diff']),
  node('git_sync', 'skill', 30, 290, 1340, ['git_diff']),
  node('web_search', 'leaf', 22, 180, 760),
  node('summarize', 'leaf', 16, 120, 600),
  node('git_diff', 'leaf', 18, 150, 540),
  node('changelog', 'leaf', 7, 60, 210),
];

function show(state: Partial<ReturnType<typeof useStore.getState>> = {}) {
  useStore.setState({
    ogNodes: NODES,
    ogSel: 'brain',
    ogView: 'graph',
    reconnecting: false,
    loaded: { ...INITIAL.loaded, og: true },
    ...state,
  });
  return render(<OgExplorer />);
}

function graph(): SVGSVGElement {
  const svg = screen.getByRole('img', { name: 'ObjectGraph dependency diagram' });
  if (!(svg instanceof SVGSVGElement)) throw new Error('no graph');
  return svg;
}

function graphNode(id: string): SVGGElement {
  const g = graph().querySelector<SVGGElement>(`g[data-id="${id}"]`);
  if (!g) throw new Error(`no node ${id}`);
  return g;
}

/** The node's own circle: after its focus ring and its selection glow. */
function nodeCircle(id: string): SVGCircleElement {
  return graphNode(id).querySelectorAll<SVGCircleElement>(':scope > circle')[2];
}

function shownIds(): string[] {
  return [...graph().querySelectorAll('g[data-id]')].map((g) => g.getAttribute('data-id') ?? '');
}

function edges(): SVGPathElement[] {
  return [...graph().querySelectorAll<SVGPathElement>('path[marker-end]')];
}

/** The value printed under a stat card's label. */
function stat(label: string): string | null | undefined {
  return screen.getByText(label).nextElementSibling?.textContent;
}

beforeEach(() => {
  data.loadOg.mockResolvedValue(undefined);
});

afterEach(() => {
  cleanup();
  useStore.setState(INITIAL, true);
  vi.clearAllMocks();
});

describe('OgExplorer screen', () => {
  it('loads the graph when it opens', () => {
    show();
    expect(data.loadOg).toHaveBeenCalledTimes(1);
  });

  it('shows the header, the explainer and the description', () => {
    show();
    expect(screen.getByRole('heading', { level: 1, name: 'OG explorer' })).toBeTruthy();
    expect(screen.getByText('how Hachi reads only what a task needs')).toBeTruthy();
    expect(screen.getByRole('note', { name: 'ObjectGraph explainer' }).textContent).toContain(
      '.og three-pass reading',
    );
    expect(
      screen.getByText(/The \.og library is an object graph, read in three passes/),
    ).toBeTruthy();
  });

  it('sums the graph in four stat cards', () => {
    show();
    expect(stat('Nodes')).toBe('8');
    expect(stat('If fully loaded')).toBe('9.3K');
    expect(stat('Index-pass cost')).toBe('177');
    expect(stat('Tokens avoided')).toBe('98%');
  });

  it('shows zero stats and says the index is empty when there are no nodes', () => {
    show({ ogNodes: [] });
    expect(stat('Nodes')).toBe('0');
    expect(stat('If fully loaded')).toBe('0.0K');
    expect(stat('Index-pass cost')).toBe('0');
    expect(stat('Tokens avoided')).toBe('0%');
    expect(screen.getByText('Skill index is empty')).toBeTruthy();
    expect(
      screen.getByText(/The gateway is connected but no \.og skills have been indexed yet/),
    ).toBeTruthy();
    expect(screen.queryByRole('img', { name: 'ObjectGraph dependency diagram' })).toBeNull();
    expect(screen.queryByText('Three-pass read')).toBeNull();
  });

  it('says it is not connected when there are no nodes and the gateway is unreachable', () => {
    show({ ogNodes: [], reconnecting: true });
    expect(screen.getByText('Not connected')).toBeTruthy();
    expect(screen.getByText(/Connect to a running Hachi gateway/)).toBeTruthy();
    expect(screen.queryByText('Skill index is empty')).toBeNull();
  });

  it('starts on the root when the selection is not in the graph', () => {
    show({ ogSel: 'missing' });
    expect(useStore.getState().ogSel).toBe('brain');
  });

  it('starts on the most connected node when the graph has no root', () => {
    show({
      ogSel: 'missing',
      ogNodes: [
        node('a', 'skill', 1, 1, 10, ['b']),
        node('b', 'skill', 1, 1, 10, ['c']),
        node('c', 'leaf', 1, 1, 10),
        node('d', 'leaf', 1, 1, 10),
      ],
    });
    expect(useStore.getState().ogSel).toBe('b');
  });

  it('prefers the root to a better connected node', () => {
    show({
      ogSel: 'missing',
      ogNodes: [
        node('hub', 'skill', 1, 1, 10, ['a', 'b', 'c']),
        node('a', 'leaf', 1, 1, 10),
        node('b', 'leaf', 1, 1, 10),
        node('c', 'leaf', 1, 1, 10),
        node('top', 'root', 1, 1, 10, ['a']),
      ],
    });
    expect(useStore.getState().ogSel).toBe('top');
  });

  it('keeps a selection that is in the graph', () => {
    show({ ogSel: 'git_sync' });
    expect(useStore.getState().ogSel).toBe('git_sync');
  });
});

describe('OgExplorer graph', () => {
  it('shows the selection, its dependencies, and theirs, largest first', () => {
    show();
    expect(shownIds()).toEqual([
      'brain',
      'deep_research',
      'code_review',
      'git_sync',
      'web_search',
      'summarize',
      'git_diff',
    ]);
  });

  it('names each node with its kind, its token counts, and whether it is selected', () => {
    show();
    expect(graphNode('brain').getAttribute('aria-label')).toBe(
      'brain.og (root): index 12 tokens, full 2140 tokens, selected',
    );
    expect(graphNode('brain').getAttribute('aria-pressed')).toBe('true');
    expect(graphNode('git_diff').getAttribute('aria-label')).toBe(
      'git_diff.og (leaf): index 18 tokens, full 540 tokens',
    );
    expect(graphNode('git_diff').getAttribute('aria-pressed')).toBe('false');
  });

  it('puts the selection in the left column and spreads each tier down its column', () => {
    show();
    const at = (id: string) => [
      nodeCircle(id).getAttribute('cx'),
      nodeCircle(id).getAttribute('cy'),
    ];
    expect(at('brain')).toEqual(['150', '230']);
    expect(at('deep_research')).toEqual(['430', '115']);
    expect(at('code_review')).toEqual(['430', '230']);
    expect(at('git_sync')).toEqual(['430', '345']);
    expect(at('web_search')).toEqual(['720', '115']);
    expect(at('git_diff')).toEqual(['720', '345']);
  });

  it('sizes each node by its full tokens', () => {
    show();
    expect(nodeCircle('brain').getAttribute('r')).toBe('26');
    expect(nodeCircle('deep_research').getAttribute('r')).toBe('24.878504672897197');
  });

  it('prints the index tokens in each node and the name without .og under it', () => {
    show();
    const texts = [...graphNode('brain').querySelectorAll(':scope > text')].map(
      (t) => t.textContent,
    );
    expect(texts).toEqual(['12', 'brain']);
  });

  it('shortens a long graph label and keeps the full name in a title', () => {
    const long = 'summarize_quarterly_customer_feedback_threads';
    show({
      ogNodes: [
        node('brain', 'root', 12, 140, 2140, ['long_skill']),
        {
          id: 'long_skill',
          name: `${long}.og`,
          kind: 'skill',
          index: 8,
          dense: 40,
          full: 400,
          deps: [],
        },
      ],
    });
    const g = graphNode('long_skill');
    const texts = [...g.querySelectorAll(':scope > text')].map((t) => t.textContent);
    expect(texts).toEqual(['8', 'summarize_quarterly_cus…']);
    expect(g.firstElementChild?.tagName.toLowerCase()).toBe('title');
    expect(g.querySelector('title')?.textContent).toBe(`${long}.og`);
  });

  it('draws an edge for each dependency between shown nodes, the selection’s highlighted', () => {
    show();
    const all = edges();
    expect(all).toHaveLength(7);
    const first = all[0];
    expect(first.getAttribute('d')).toBe(
      'M 176 230 C 290.5607476635514 230, 290.5607476635514 115, 405.1214953271028 115',
    );
    expect(first.getAttribute('stroke')).toBe('var(--hachi-trust)');
    expect(first.getAttribute('stroke-width')).toBe('2.2');
    expect(first.getAttribute('stroke-dasharray')).toBe('5 4');
    expect(first.getAttribute('marker-end')).toBe('url(#ogarrowOn)');
    expect(first.getAttribute('opacity')).toBe('0.9');
    const quiet = all.filter((e) => e.getAttribute('stroke') === 'var(--hachi-line)');
    expect(quiet).toHaveLength(4);
    expect(quiet[0].getAttribute('stroke-width')).toBe('1.3');
    expect(quiet[0].getAttribute('stroke-dasharray')).toBe('0');
    expect(quiet[0].getAttribute('marker-end')).toBe('url(#ogarrow)');
    expect(quiet[0].getAttribute('opacity')).toBe('0.22');
  });

  it('shows what depends on a node that has no dependencies', () => {
    show({ ogSel: 'git_diff' });
    expect(shownIds()).toEqual(['git_diff', 'code_review', 'git_sync']);
    expect(edges()).toHaveLength(2);
  });

  it('keeps at most 16 nodes in a tier, the largest ones', () => {
    const many = Array.from({ length: 20 }, (_, i) => node(`s${i}`, 'skill', 1, 1, 100 + i));
    show({
      ogSel: 'hub',
      ogNodes: [
        node(
          'hub',
          'root',
          1,
          1,
          50,
          many.map((n) => n.id),
        ),
        ...many,
      ],
    });
    const ids = shownIds();
    expect(ids).toHaveLength(17);
    expect(ids.slice(1, 3)).toEqual(['s19', 's18']);
    expect(ids).not.toContain('s3');
  });

  it('lights a hovered node and its neighbors and dims the rest', () => {
    show();
    fireEvent.mouseEnter(graphNode('code_review'));
    expect(nodeCircle('code_review').getAttribute('opacity')).toBe('1');
    expect(nodeCircle('brain').getAttribute('opacity')).toBe('1');
    expect(nodeCircle('git_diff').getAttribute('opacity')).toBe('1');
    expect(nodeCircle('deep_research').getAttribute('opacity')).toBe('0.35');
    expect(edges().filter((e) => e.getAttribute('stroke') === 'var(--hachi-trust)')).toHaveLength(
      2,
    );

    fireEvent.mouseLeave(graphNode('code_review'));
    expect(nodeCircle('deep_research').getAttribute('opacity')).toBe('1');
    expect(nodeCircle('git_diff').getAttribute('opacity')).toBe('0.35');
  });

  it('lights a focused node the same way', () => {
    show();
    fireEvent.focus(graphNode('git_sync'));
    expect(nodeCircle('deep_research').getAttribute('opacity')).toBe('0.35');
    expect(nodeCircle('git_diff').getAttribute('opacity')).toBe('1');
    fireEvent.blur(graphNode('git_sync'));
    expect(nodeCircle('deep_research').getAttribute('opacity')).toBe('1');
  });

  it('marks the selected node with a glow and a thicker ring', () => {
    show();
    const glow = graphNode('brain').querySelectorAll(':scope > circle')[1];
    expect(glow.getAttribute('opacity')).toBe('0.18');
    expect(nodeCircle('brain').getAttribute('stroke-width')).toBe('2.5');
    expect(nodeCircle('code_review').getAttribute('stroke-width')).toBe('1.6');
  });

  it('re-centers on a node when you click it', () => {
    show();
    fireEvent.click(graphNode('deep_research'));
    expect(useStore.getState().ogSel).toBe('deep_research');
    expect(nodeCircle('deep_research').getAttribute('cx')).toBe('150');
  });

  it('selects the focused node on Enter or Space', () => {
    show();
    fireEvent.keyDown(graphNode('code_review'), { key: 'Enter' });
    expect(useStore.getState().ogSel).toBe('code_review');
    fireEvent.keyDown(graphNode('git_diff'), { key: ' ' });
    expect(useStore.getState().ogSel).toBe('git_diff');
  });

  // BB-208: arrow keys used to select, which re-centers the graph and reorders
  // the nodes under you; now they move focus, and Enter or Space selects.
  it('moves focus to the next or previous node, left to right then top to bottom, on an arrow key (BB-208)', () => {
    show();
    const focused = () => document.activeElement?.getAttribute('data-id');
    graphNode('code_review').focus();
    fireEvent.keyDown(graphNode('code_review'), { key: 'ArrowRight' });
    expect(focused()).toBe('git_sync');
    fireEvent.keyDown(graphNode('git_sync'), { key: 'ArrowLeft' });
    expect(focused()).toBe('code_review');
    fireEvent.keyDown(graphNode('code_review'), { key: 'ArrowDown' });
    expect(focused()).toBe('git_sync');
    fireEvent.keyDown(graphNode('git_sync'), { key: 'ArrowUp' });
    expect(focused()).toBe('code_review');
    fireEvent.keyDown(graphNode('code_review'), { key: 'ArrowUp' });
    expect(focused()).toBe('deep_research');
  });

  it('keeps the selection and the graph in place while arrow keys move focus (BB-208)', () => {
    show();
    graphNode('brain').focus();
    fireEvent.keyDown(graphNode('brain'), { key: 'ArrowDown' });
    fireEvent.keyDown(graphNode('deep_research'), { key: 'ArrowDown' });
    expect(document.activeElement?.getAttribute('data-id')).toBe('code_review');
    expect(useStore.getState().ogSel).toBe('brain');
    expect(nodeCircle('brain').getAttribute('cx')).toBe('150');
    expect(shownIds()).toHaveLength(7);
  });

  it('lights the node an arrow key reaches, as a hover does (BB-208)', () => {
    show();
    graphNode('brain').focus();
    fireEvent.keyDown(graphNode('brain'), { key: 'ArrowDown' });
    fireEvent.keyDown(graphNode('deep_research'), { key: 'ArrowDown' });
    fireEvent.keyDown(graphNode('code_review'), { key: 'ArrowDown' });
    expect(nodeCircle('git_sync').getAttribute('opacity')).toBe('1');
    expect(nodeCircle('git_diff').getAttribute('opacity')).toBe('1');
    expect(nodeCircle('deep_research').getAttribute('opacity')).toBe('0.35');
  });

  it('selects the node an arrow key reaches on Enter (BB-208)', () => {
    show();
    graphNode('brain').focus();
    fireEvent.keyDown(graphNode('brain'), { key: 'ArrowDown' });
    fireEvent.keyDown(graphNode('deep_research'), { key: 'ArrowDown' });
    fireEvent.keyDown(graphNode('code_review'), { key: 'Enter' });
    expect(useStore.getState().ogSel).toBe('code_review');
  });

  it('does nothing on an arrow key past either end', () => {
    show();
    graphNode('brain').focus();
    fireEvent.keyDown(graphNode('brain'), { key: 'ArrowLeft' });
    expect(document.activeElement?.getAttribute('data-id')).toBe('brain');
    graphNode('git_diff').focus();
    fireEvent.keyDown(graphNode('git_diff'), { key: 'ArrowRight' });
    expect(document.activeElement?.getAttribute('data-id')).toBe('git_diff');
    expect(useStore.getState().ogSel).toBe('brain');
  });

  it('explains the colors and sizes in a legend', () => {
    show();
    for (const text of ['root (brain)', 'skill', 'leaf']) {
      expect(screen.getByText(text)).toBeTruthy();
    }
    expect(screen.getByText('label = index-pass tokens · size = full size')).toBeTruthy();
  });
});

describe('OgExplorer tree', () => {
  function rows(): HTMLElement[] {
    return within(screen.getByText('Object graph').parentElement?.parentElement ?? document.body)
      .getAllByRole('button')
      .filter((b) => b.textContent?.endsWith('t') && b.tagName === 'DIV');
  }

  it('lists every node with its full size, grouped by kind', () => {
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Tree' }));
    expect(useStore.getState().ogView).toBe('tree');
    expect(screen.queryByRole('img', { name: 'ObjectGraph dependency diagram' })).toBeNull();
    const tree = screen.getByText('Object graph').parentElement?.parentElement ?? document.body;
    expect([...tree.querySelectorAll('p')].map((p) => p.textContent)).toEqual([
      'Roots',
      'Skills',
      'Leaves',
    ]);
    expect(rows().map((r) => r.textContent)).toEqual([
      'brain.og2140t',
      'code_review.og1720t',
      'deep_research.og1980t',
      'git_sync.og1340t',
      'changelog.og210t',
      'git_diff.og540t',
      'summarize.og600t',
      'web_search.og760t',
    ]);
    expect(rows().every((r) => r.style.marginLeft === '')).toBe(true);
    expect(rows()[0].getAttribute('aria-current')).toBe('true');
    expect(rows()[1].getAttribute('aria-current')).toBeNull();
  });

  it('leaves out a group that has no nodes', () => {
    show({ ogNodes: NODES.filter((n) => n.kind !== 'root'), ogView: 'tree' });
    expect(screen.queryByText('Roots')).toBeNull();
    expect(screen.getByText('Skills')).toBeTruthy();
    expect(screen.getByText('Leaves')).toBeTruthy();
  });

  it('selects a row on click, Enter or Space', () => {
    show({ ogView: 'tree' });
    fireEvent.click(rows()[1]);
    expect(useStore.getState().ogSel).toBe('code_review');
    fireEvent.keyDown(rows()[3], { key: 'Enter' });
    expect(useStore.getState().ogSel).toBe('git_sync');
    fireEvent.keyDown(rows()[7], { key: ' ' });
    expect(useStore.getState().ogSel).toBe('web_search');
  });

  it('says which view is on (BB-213)', () => {
    show();
    expect(screen.getByRole('button', { name: 'Graph', pressed: true })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Tree', pressed: false })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Tree' }));
    expect(screen.getByRole('button', { name: 'Tree', pressed: true })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Graph', pressed: false })).toBeTruthy();
  });

  it('switches back to the graph', () => {
    show({ ogView: 'tree' });
    fireEvent.click(screen.getByRole('button', { name: 'Graph' }));
    expect(useStore.getState().ogView).toBe('graph');
    expect(graph()).toBeTruthy();
  });
});

describe('OgExplorer details', () => {
  /** The three-pass card holds its title as a direct child. */
  function passes(): HTMLElement {
    const el = screen.getByText('Three-pass read').parentElement;
    if (!el) throw new Error('no three-pass card');
    return el;
  }

  /** The connections card holds its title inside its header row. */
  function links(): HTMLElement {
    const el = screen.getByText('Connections').parentElement?.parentElement;
    if (!el) throw new Error('no connections card');
    return el;
  }

  it('shows the selected node and its three passes', () => {
    show();
    const card = passes();
    expect(within(card).getByText('brain.og')).toBeTruthy();
    expect(within(card).getByText('root')).toBeTruthy();
    expect(card.textContent).toContain(
      '1 · Index12 tokSignature + summary. Loaded first, for routing.',
    );
    expect(card.textContent).toContain(
      '2 · Dense140 tokCompressed body. Loaded when the node is selected.',
    );
    expect(card.textContent).toContain(
      '3 · Full2140 tokComplete source. Loaded only if the task drills in.',
    );
  });

  it('compares the index pass with the whole node', () => {
    show();
    const card = passes();
    expect(within(card).getByText('Index-pass vs the whole node')).toBeTruthy();
    expect(within(card).getByText('−99% tokens')).toBeTruthy();
    expect(within(card).getByText('vs full: 2140 tok')).toBeTruthy();
    const bar = within(card).getByText('12', { selector: 'span' }).parentElement;
    expect(bar?.style.width).toBe('1%');
  });

  it('rounds the saving to the nearest percent', () => {
    show({ ogSel: 'git_diff' });
    expect(within(passes()).getByText('−97% tokens')).toBeTruthy();
  });

  it('lists what the node depends on and what uses it', () => {
    show({ ogSel: 'deep_research' });
    const card = links();
    expect(within(card).getByText('Depends on')).toBeTruthy();
    expect(
      within(card)
        .getAllByRole('button')
        .map((b) => b.textContent),
    ).toEqual(['web_search.og 22t', 'summarize.og 16t', 'brain.og']);
    expect(within(card).getByText('Used by')).toBeTruthy();
  });

  it('moves to a connection when you select it', () => {
    show({ ogSel: 'deep_research' });
    fireEvent.click(within(links()).getByRole('button', { name: /^summarize\.og/ }));
    expect(useStore.getState().ogSel).toBe('summarize');
    fireEvent.click(within(links()).getByRole('button', { name: 'deep_research.og' }));
    expect(useStore.getState().ogSel).toBe('deep_research');
  });

  it('says a node with no dependencies is a leaf', () => {
    show({ ogSel: 'web_search' });
    expect(
      within(links()).getByText('Leaf node with no dependencies. Cheapest to load.'),
    ).toBeTruthy();
  });

  it('leaves out Used by when nothing uses the node', () => {
    show();
    expect(within(links()).queryByText('Used by')).toBeNull();
  });
});

describe('OgExplorer savings for nodes the ratio doesn’t fit (BB-207)', () => {
  function passes(): HTMLElement {
    const el = screen.getByText('Three-pass read').parentElement;
    if (!el) throw new Error('no three-pass card');
    return el;
  }

  it('shows an empty value and no bar for a node with no full content', () => {
    show({ ogNodes: [...NODES, node('identity', 'skill', 4, 18, 0)], ogSel: 'identity' });
    const card = passes();
    expect(card.textContent).not.toMatch(/Infinity|NaN/);
    expect(within(card).getByText(EMPTY_VALUE)).toBeTruthy();
    expect(within(card).getByText('vs full: 0 tok')).toBeTruthy();
    expect(within(card).queryByText('4', { selector: 'span' })).toBeNull();
  });

  it('shows the extra cost when the index pass is bigger than the full pass', () => {
    show({ ogNodes: [...NODES, node('tiny', 'leaf', 9, 40, 6)], ogSel: 'tiny' });
    const card = passes();
    expect(within(card).getByText('+50% tokens')).toBeTruthy();
    const bar = within(card).getByText('9', { selector: 'span' }).parentElement;
    expect(bar?.style.width).toBe('100%');
  });
});

describe('OgExplorer while the graph loads (BB-209)', () => {
  const loading = { ...INITIAL.loaded, og: false };

  it('shows a loading state, not the empty index, until the first load ends', () => {
    show({ ogNodes: [], loaded: loading });
    expect(screen.getByRole('status').textContent).toContain('Loading the graph…');
    expect(screen.queryByText('Skill index is empty')).toBeNull();
    expect(screen.queryByText('Not connected')).toBeNull();
  });

  it('shows no figures in the stat cards until the first load ends', () => {
    show({ ogNodes: [], loaded: loading });
    for (const label of ['Nodes', 'If fully loaded', 'Index-pass cost', 'Tokens avoided']) {
      expect(stat(label)).toBe(EMPTY_VALUE);
    }
  });

  it('shows the empty index once the load ends with no nodes', () => {
    show({ ogNodes: [], loaded: loading });
    act(() => useStore.setState({ loaded: { ...loading, og: true } }));
    expect(screen.queryByRole('status')).toBeNull();
    expect(screen.getByText('Skill index is empty')).toBeTruthy();
    expect(stat('Nodes')).toBe('0');
  });
});

// BB-1484: a load that a change overtook must not bring back what was there before it.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useStore } from '../../store/store';
import { deleteRoutineLive, loadWork, pauseRoutineLive } from './work';

const SCHEDULES = '/schedules';

/**
 * Answers like the gateway, and holds back the paths in `held` until told: the answer to a
 * question, but the whole work of a change.
 */
class Gateway {
  schedules = [{ schedule_id: 'tidy', name: 'Tidy', kind: 'cron', enabled: true }];
  held = new Set<string>();
  isBroken = false;
  private waiting: { path: string; release: () => void }[] = [];

  /** Release the oldest answer to a path. */
  async release(path: string): Promise<void> {
    const isIt = (each: { path: string }) => each.path === path;
    await vi.waitFor(() => expect(this.waiting.some(isIt)).toBe(true));
    this.waiting.splice(this.waiting.findIndex(isIt), 1)[0].release();
  }

  fetch = async (address: string, options?: RequestInit): Promise<Response> => {
    const [path] = address.replace(/^.*\/api/, '').split('?');
    const method = options?.method ?? 'GET';
    const answer = method === 'GET' ? this.answer(method, path) : null;
    if (this.held.has(path)) {
      await new Promise<void>((release) => this.waiting.push({ path, release }));
    }
    return answer ?? this.answer(method, path);
  };

  private answer(method: string, path: string): Response {
    if (method !== 'GET' && this.isBroken) return Response.json({}, { status: 500 });
    if (method === 'DELETE') this.schedules = [];
    if (method === 'PUT') this.schedules = this.schedules.map((s) => ({ ...s, enabled: false }));
    if (path === SCHEDULES) return Response.json({ schedules: this.schedules });
    return Response.json(path === '/runs' ? { runs: [] } : []);
  }
}

const routines = () => useStore.getState().routines;
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));

describe('a load while you change a routine', () => {
  let gateway: Gateway;
  /** What the page showed after the change, one entry for each new list. */
  let shown: string[];

  beforeEach(async () => {
    gateway = new Gateway();
    vi.stubGlobal('fetch', gateway.fetch);
    await loadWork();
    shown = [];
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  async function record(change: () => Promise<void>): Promise<void> {
    const done = change();
    const stop = useStore.subscribe((now, before) => {
      if (now.routines === before.routines) return;
      shown.push(now.routines.map((r) => `${r.title}${r.paused ? ' paused' : ''}`).join());
    });
    await done;
    await settle();
    stop();
  }

  it('does not bring a deleted routine back with an answer that comes after the deletion', async () => {
    gateway.held.add(SCHEDULES);
    const poll = loadWork();
    gateway.held.clear();

    await record(async () => {
      await deleteRoutineLive(routines()[0].id);
      await gateway.release(SCHEDULES);
      await poll;
    });

    expect(shown.filter(Boolean)).toEqual([]);
    expect(routines()).toEqual([]);
  });

  it('does not bring it back with an answer that comes before the one to the deletion', async () => {
    gateway.held.add(SCHEDULES);
    const poll = loadWork();
    gateway.held = new Set(['/schedules/tidy']);

    await record(async () => {
      const deletion = deleteRoutineLive(routines()[0].id);
      await gateway.release(SCHEDULES);
      await poll;
      await gateway.release('/schedules/tidy');
      await deletion;
    });

    expect(shown.filter(Boolean)).toEqual([]);
    expect(routines()).toEqual([]);
  });

  it('does not bring it back with a load that starts while the deletion runs', async () => {
    gateway.held.add('/schedules/tidy');

    await record(async () => {
      const deletion = deleteRoutineLive(routines()[0].id);
      await loadWork();
      await gateway.release('/schedules/tidy');
      await deletion;
    });

    expect(shown.filter(Boolean)).toEqual([]);
    expect(routines()).toEqual([]);
  });

  it('does not show a paused routine as running again', async () => {
    gateway.held.add(SCHEDULES);
    const poll = loadWork();
    gateway.held.clear();

    await record(async () => {
      await pauseRoutineLive(routines()[0].id);
      await gateway.release(SCHEDULES);
      await poll;
    });

    expect(new Set(shown)).toEqual(new Set(['Tidy paused']));
  });

  it('shows the routine again when the gateway could not delete it', async () => {
    gateway.isBroken = true;

    await deleteRoutineLive(routines()[0].id);
    await settle();

    expect(routines().map((routine) => routine.title)).toEqual(['Tidy']);
  });
});

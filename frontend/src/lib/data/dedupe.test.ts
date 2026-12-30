// BB-1477: a reload after a change must not get the answer to a question asked before it.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useStore } from '../store/store';
import { loadConfig, setSafetyLive } from './domains/config';
import { addFact, loadMemory } from './domains/memory';

/** Answers like the gateway, but holds back the first answer to each path in `held`. */
class Gateway {
  facts = ['The cat is called Miso'];
  tier = 'guided';
  asked: string[] = [];
  private releases = new Map<string, () => void>();

  constructor(private held: string[]) {}

  release(path: string): void {
    this.releases.get(path)?.();
  }

  fetch = async (address: string, options?: RequestInit): Promise<Response> => {
    const path = address.replace(/^.*\/api/, '');
    const method = options?.method ?? 'GET';
    this.asked.push(`${method} ${path}`);
    const answer = this.answer(method, path, String(options?.body));
    if (method === 'GET' && this.held.includes(path)) {
      this.held = this.held.filter((each) => each !== path);
      await new Promise<void>((resolve) => this.releases.set(path, resolve));
    }
    return answer;
  };

  private answer(method: string, path: string, body: string): Response {
    if (method === 'POST') this.facts.push(JSON.parse(body).text);
    if (method === 'PUT') this.tier = JSON.parse(body).permissions.tier;
    if (path === '/config') return Response.json({ permissions: { tier: this.tier } });
    if (path !== '/memory') return Response.json({ id: 'profile:new' });
    const facts = this.facts.map((text) => ({ id: text, text, source: 'preference' }));
    return Response.json({ groups: [{ id: 'user_profile', title: 'About you', facts }] });
  }
}

function shownFacts(): string[] {
  return useStore.getState().memGroups.flatMap((group) => group.facts.map((fact) => fact.text));
}

function connect(...held: string[]): Gateway {
  const gateway = new Gateway(held);
  vi.stubGlobal('fetch', gateway.fetch);
  return gateway;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('a reload while an earlier one still runs', () => {
  it('shares the earlier one when nothing has changed', async () => {
    const gateway = connect('/memory');
    const loads = [loadMemory(), loadMemory()];
    gateway.release('/memory');
    await Promise.all(loads);

    expect(gateway.asked).toEqual(['GET /memory']);
  });

  it('shows a fact that was saved meanwhile', async () => {
    const gateway = connect('/memory');
    const before = loadMemory();
    const saving = addFact('user_profile', 'The key is under the mat');
    await vi.waitFor(() => expect(gateway.asked).toContain('POST /memory/facts'));
    gateway.release('/memory');
    await Promise.all([before, saving]);

    expect(shownFacts()).toEqual(['The cat is called Miso', 'The key is under the mat']);
  });

  it('shows the safety level that was saved meanwhile', async () => {
    const gateway = connect('/config');
    const before = loadConfig();
    const saving = setSafetyLive('open');
    await vi.waitFor(() => expect(gateway.asked).toContain('PUT /config/permissions'));
    gateway.release('/config');
    await Promise.all([before, saving]);

    expect(useStore.getState().safety).toBe('open');
  });
});

import { invalidate } from '../../lib/data/cache';
import { ApiError, apiGet, apiSend, USE_MOCKS } from '../../lib/data/client';
import { loadMemory } from '../../lib/data/domains/memory';
import type { components } from '../../lib/data/schema';
import { useStore } from '../../lib/store/store';

/** A message that taught Hachi a fact. */
export type FactSource = components['schemas']['SourceMessageItem'];

// The schema doesn't describe this answer. `ok` is false when nothing was deleted.
interface ForgetAnswer {
  ok?: boolean;
  error?: string;
}

function factPath(factId: string): string {
  return `/memory/facts/${encodeURIComponent(factId)}`;
}

/** Return the messages that a fact came from, oldest first, or none if that isn't known. */
export async function loadFactSources(factId: string): Promise<FactSource[]> {
  if (USE_MOCKS) return [];
  const { items } = await apiGet<components['schemas']['SourceMessageList']>(
    `${factPath(factId)}/sources`,
  );
  return items;
}

/**
 * Forget a fact, and take it off the Memory screen once the gateway has done it.
 *
 * Throws an error whose message can be shown when the fact is still there.
 */
export async function forgetFact(factId: string, erasesMessages: boolean): Promise<void> {
  if (!USE_MOCKS) await sendForget(factId, erasesMessages);
  const { memGroups, hydrate } = useStore.getState();
  hydrate({
    memGroups: memGroups.map((group) => ({
      ...group,
      facts: group.facts.filter((fact) => fact.id !== factId),
    })),
  });
  invalidate('memory');
  void loadMemory();
}

async function sendForget(factId: string, erasesMessages: boolean): Promise<void> {
  const query = erasesMessages ? '?erase_messages=true' : '';
  let answer: ForgetAnswer | undefined;
  try {
    answer = await apiSend<ForgetAnswer>('DELETE', factPath(factId) + query);
  } catch (err) {
    if (err instanceof ApiError && err.status === 403) {
      throw new Error(
        'Nothing was erased or forgotten. One of the messages is in a conversation that ' +
          'another app or person started. To forget only the fact, turn off erasing.',
      );
    }
    throw new Error("Hachi couldn't confirm that the fact was deleted. Try again.");
  }
  if (!answer?.ok) {
    throw new Error(`The fact wasn't deleted: ${answer?.error ?? 'Hachi gave no reason'}.`);
  }
}

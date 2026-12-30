// What a save on the routing panel sends, when the routing may have changed since it loaded.

import type { RoutingResponse } from '../data';

export type CapabilityModels = Record<string, string[]>;

/** Return the models of each task by the task's name. */
export function modelsByCapability(routing: RoutingResponse): CapabilityModels {
  return Object.fromEntries((routing.capabilities ?? []).map((row) => [row.name, row.models]));
}

/**
 * Put only the person's changes on top of the routing that is saved now. Everything else
 * may be older than what a removed provider or another window has saved since (BB-628).
 */
export function applyRoutingChanges(
  loaded: RoutingResponse,
  edited: { defaultModel: string; models: CapabilityModels },
  current: RoutingResponse,
): { defaultModel: string; models: CapabilityModels } {
  const before = modelsByCapability(loaded);
  const models = modelsByCapability(current);
  for (const [name, chosen] of Object.entries(edited.models)) {
    if (chosen.join('\n') !== (before[name] ?? []).join('\n')) models[name] = chosen;
  }
  const isDefaultChanged = edited.defaultModel !== loaded.default_model;
  return {
    defaultModel: isDefaultChanged ? edited.defaultModel : current.default_model,
    models,
  };
}

// Tests for the voice pipeline's VAD cutoff.
//
// VAD cutoff: SILENCE_HANGOVER_MS must be the time of 25 frames at 60 Hz (reduced from 40).
//
// These run in vitest with no real network or browser audio APIs.

import { describe, expect, it } from 'vitest';

// ─── VAD hangover constant ───────────────────────────────────────────────────

describe('ContinuousVoice: SILENCE_HANGOVER_MS', () => {
  it('SILENCE_HANGOVER_MS runs out with the 25th frame at 60 Hz (reduced from 40)', async () => {
    // Import just the exported constant (module-level only; no component render).
    const mod = await import('./ContinuousVoice');
    expect(Math.ceil(mod.SILENCE_HANGOVER_MS / (1000 / 60))).toBe(25);
  });
});

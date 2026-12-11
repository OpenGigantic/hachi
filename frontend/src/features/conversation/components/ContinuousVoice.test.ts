// Tests for the voice pipeline's VAD cutoff.
//
// VAD cutoff: SILENCE_HANGOVER_FRAMES constant must be 25 (reduced from 40).
//
// These run in vitest with no real network or browser audio APIs.

import { describe, expect, it } from 'vitest';

// ─── VAD hangover constant ───────────────────────────────────────────────────

describe('ContinuousVoice: SILENCE_HANGOVER_FRAMES', () => {
  // The constant is not exported, so we verify it by reading the module source
  // directly.  This keeps the test cheap and avoids rendering the component.
  it('SILENCE_HANGOVER_FRAMES is 25 (reduced from 40)', async () => {
    // Import just the exported constant (module-level only; no component render).
    const mod = await import('./ContinuousVoice');
    expect(mod.SILENCE_HANGOVER_FRAMES).toBe(25);
  });
});

import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { GLOBAL_CSS, stateRules } from './state-rules';

// Regression guard for BB-227 (WCAG 2.4.7 Focus Visible): text fields and custom
// controls must not hide the global keyboard focus ring with `outline: none` or
// `outline: 0` unless a replacement focus indicator is defined on the element or
// its container (`:focus`, `:focus-visible`, or `:focus-within`).

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, '..', 'src');

function walkFiles(dir: string, suffix: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...walkFiles(full, suffix));
    } else if (entry.name.endsWith(suffix)) {
      out.push(full);
    }
  }
  return out.sort();
}

const OUTLINE_NONE_RE = /(?:^|;)\s*outline\s*:\s*(?:none|0)(?:\s|;|$)/i;
const INLINE_OUTLINE_NONE_RE = /outline\s*:\s*(?:['"]none['"]|0\b)/;

function findModuleViolations(
  rawCss: string,
  relPath: string,
  globalRules: ReturnType<typeof stateRules>,
  pairedTsx: string | null,
): string[] {
  const css = rawCss.replace(/\/\*[\s\S]*?\*\//g, '');
  const moduleRules = stateRules(css);

  // Check if the module defines a `:focus-within` container indicator (e.g. `.inputRow:focus-within`).
  // Note: `stateRules` in state-rules.ts only indexes hover/focus/focus-visible/active, so scan
  // `:focus-within` directly here.
  const hasFocusWithin = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].some(([, sel, body]) => {
    if (!sel.split(',').some((part) => /^\.[\w-]+:focus-within\b/.test(part.trim()))) {
      return false;
    }
    if (OUTLINE_NONE_RE.test(body)) return false;
    return /(?:^|;)\s*(?:outline|border-color|box-shadow)\s*:/i.test(body);
  });

  // Check if a paired TSX file attaches a global class that has a `:focus` / `:focus-visible` rule.
  const globalFocusClasses = new Set(
    [...globalRules.entries()]
      .filter(([, byState]) => byState.has('focus') || byState.has('focus-visible'))
      .map(([cls]) => cls),
  );

  const findings: string[] = [];
  for (const [, selector, body] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (!OUTLINE_NONE_RE.test(body)) continue;
    const trimmed = selector.trim();
    const classMatch = /^\.([\w-]+)/.exec(trimmed);
    const cls = classMatch?.[1];

    // OG graph nodes draw an SVG `.focusRing` in JSX (BB-211).
    if (
      relPath === 'features/og/components/GraphNode.module.css' &&
      cls === 'node' &&
      css.includes('.focusRing') &&
      pairedTsx?.includes('focusRing')
    ) {
      continue;
    }

    if (hasFocusWithin) continue;

    // If the TSX uses this module class alongside a global class with a focus rule,
    // allow it.
    const hasGlobalFallback =
      cls !== undefined &&
      pairedTsx !== null &&
      [...globalFocusClasses].some(
        (gCls) => pairedTsx.includes(gCls) && pairedTsx.includes(`styles.${cls}`),
      );
    if (hasGlobalFallback) continue;

    const localStates = cls ? moduleRules.get(cls) : undefined;
    const hasLocalFocus =
      localStates !== undefined && (localStates.has('focus') || localStates.has('focus-visible'));
    if (hasLocalFocus && !trimmed.includes(':focus')) continue;

    findings.push(`${relPath}: ${trimmed} sets outline: none without a focus indicator`);
  }
  return findings;
}

describe('Focus rings: text fields and controls must keep a visible focus indicator', () => {
  it('catches unguarded outline: none in CSS Modules (negative control)', () => {
    const violations = findModuleViolations(
      '.field { border: 1px solid gray; outline: none; }',
      'Example.module.css',
      stateRules(GLOBAL_CSS),
      null,
    );
    expect(violations).toEqual([
      'Example.module.css: .field sets outline: none without a focus indicator',
    ]);
  });

  it('no CSS Module hides outline without a replacement focus indicator', () => {
    const globalRules = stateRules(GLOBAL_CSS);
    const modules = walkFiles(SRC, '.module.css');
    expect(modules.length).toBeGreaterThan(0);

    const violations: string[] = [];
    for (const modPath of modules) {
      const rel = relative(SRC, modPath).replaceAll('\\', '/');
      const tsxPath = modPath.replace(/\.module\.css$/, '.tsx');
      let pairedTsx: string | null = null;
      try {
        pairedTsx = readFileSync(tsxPath, 'utf-8');
      } catch {
        pairedTsx = null;
      }
      violations.push(
        ...findModuleViolations(readFileSync(modPath, 'utf-8'), rel, globalRules, pairedTsx),
      );
    }

    expect(violations).toEqual([]);
  });

  it('no TSX file sets inline outline: none', () => {
    const tsxFiles = walkFiles(SRC, '.tsx');
    const violations: string[] = [];
    for (const file of tsxFiles) {
      const rel = relative(SRC, file).replaceAll('\\', '/');
      const lines = readFileSync(file, 'utf-8').split('\n');
      for (let i = 0; i < lines.length; i += 1) {
        if (INLINE_OUTLINE_NONE_RE.test(lines[i])) {
          violations.push(`${rel}:${i + 1}: inline outline: 'none' hides focus ring`);
        }
      }
    }

    expect(violations).toEqual([]);
  });
});

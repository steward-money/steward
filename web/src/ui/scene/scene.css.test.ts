import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { PHASES } from '../../lib/sky';

// Read as text through a function, so the bundler doesn't turn the URL into an asset link (see Nav.css.test.ts).
const read = (rel: string) => readFileSync(new URL(rel, import.meta.url), 'utf8');
const css = read('./scene.css');
const TOKENS = ['sky-top', 'sky-mid', 'hill-far', 'hill-near', 'hill-front', 'water', 'trunk', 'crown', 'crown-2', 'house', 'roof', 'door', 'window', 'lit', 'path', 'sun'];
const MOTION = /@media \(prefers-reduced-motion: no-preference\)\s*\{/;

// The first block whose head matches, braces balanced.
function block(src: string, head: RegExp): string {
  const m = head.exec(src);
  if (!m) throw new Error(`no block for ${head}`);
  let depth = 0;
  for (let i = m.index + m[0].length - 1; i < src.length; i++) {
    if (src[i] === '{') depth++;
    if (src[i] === '}' && --depth === 0) return src.slice(m.index, i + 1);
  }
  throw new Error('unbalanced');
}

describe('scene.css', () => {
  it('defines every scene token for every sky phase', () => {
    for (const phase of PHASES) {
      // Day is the bare :root; every other phase has a :root[data-phase="..."] block.
      const head = phase === 'day' ? /(^|\n):root\s*\{/ : new RegExp(`:root\\[data-phase="${phase}"\\][^{]*\\{`);
      const body = block(css, head);
      for (const t of TOKENS) expect(body, `${phase} --scene-${t}`).toMatch(new RegExp(`--scene-${t}:`));
    }
  });

  it('moves only under prefers-reduced-motion: no-preference', () => {
    const motion = block(css, MOTION);
    const outside = css.replace(motion, '');
    expect(outside).not.toMatch(/animation|transition|@keyframes/);
    expect(motion).toMatch(/animation/);
    expect(motion).toMatch(/transition/);
  });

  it('moves the smoke only under no-preference', () => {
    const motion = block(css, MOTION);
    const outside = css.replace(motion, '');
    expect(outside).toMatch(/\.scene__puff\s*\{[^}]*opacity/);       // drawn still: the puffs stand in the air
    expect(outside).not.toMatch(/scene-smoke|scene__puff[^{]*\{[^}]*animation/);
    expect(motion).toMatch(/\.scene__puff[^{]*\{[^}]*animation:[^;]*scene-smoke/);
    expect(motion).toMatch(/@keyframes scene-smoke/);
  });

  it('sizes the scene by its own width, so its drawing never runs past the sides of a narrow box', () => {
    // preserveAspectRatio slice fills a box of any shape by cropping. A box narrower than the drawing's 400:110 crops
    // the sides, and the drawing then reaches past the box (past a phone's edge at large text). Height follows width
    // up to 110px, so only the top is ever cropped (text-scale.spec.ts).
    expect(css).toMatch(/(^|\n)\.scene\s*\{[^}]*width: 100%;[^}]*height: auto;[^}]*max-height: 110px;/);
    // And no box around a scene fixes its height (the class this replaces).
    for (const rel of ['./frame.css', '../machineCheck/machineCheck.css', '../../screens/Design.css']) {
      const other = read(rel);
      for (const rule of other.match(/[^{}]*scene[^{}]*\{[^}]*\}/g) ?? []) expect(rule, rel).not.toMatch(/(^|[\s;{])height:/);
    }
  });

  it('shows the finished state outside that block', () => {
    const outside = css.replace(block(css, MOTION), '');
    expect(outside).toMatch(/\[data-light='warming'\][^{]*\{[^}]*fill: var\(--scene-lit\)/);
    expect(outside).toMatch(/\.drawn-check__path\[data-drawn='true'\]\s*\{[^}]*stroke-dashoffset: 0/);
  });
});

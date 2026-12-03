import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

// Read as text through a function, so the bundler doesn't turn the URL into an asset link (see Nav.css.test.ts).
const read = (rel: string) => readFileSync(new URL(rel, import.meta.url), 'utf8');
const css = read('./manager.css');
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

describe('manager.css', () => {
  it('moves only under prefers-reduced-motion: no-preference', () => {
    const motion = block(css, MOTION);
    const outside = css.replace(motion, '');
    expect(outside).not.toMatch(/animation|transition|@keyframes/);
    for (const name of ['fill', 'ring', 'tint', 'breathe']) expect(motion, name).toMatch(new RegExp(`@keyframes manager-${name}`));
  });

  it('shows the overview line full, no ring and no dots outside that block', () => {
    const outside = css.replace(block(css, MOTION), '');
    expect(outside).toMatch(/\.manager-tl__fill\s*\{[^}]*bottom:\s*\d/);
    expect(outside).toMatch(/\.manager-tl__icon::after\s*\{[^}]*opacity:\s*0/);
    expect(outside).toMatch(/\.manager-dots\s*\{[^}]*display:\s*none/);
  });

  it('keeps the dots of a running line visible under reduced motion', () => {
    const outside = css.replace(block(css, MOTION), '');
    expect(outside).toMatch(/\.manager-line \.manager-dots\s*\{[^}]*display:\s*flex/);
  });
});

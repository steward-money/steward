// A stylesheet stays loaded once its screen has been opened (the spare key's comes with Settings and the first run), so
// a print rule that hides the page must say when it applies. One that hides `body *` or `*` outright blanks every other
// page's printout until a reload. Scope it to the screen that wants it, e.g. `body:has(.spare-key-print) *`.
import { describe, expect, it } from 'vitest';
import { allCss, rules } from '../test-css';

/** The text inside each `@media print { ... }` block of a stylesheet. */
function printBlocks(css: string): string[] {
  const out: string[] = [];
  for (const m of css.matchAll(/@media[^{]*\bprint\b[^{]*\{/g)) {
    let depth = 1;
    let i = m.index! + m[0].length;
    const start = i;
    for (; i < css.length && depth > 0; i++) {
      if (css[i] === '{') depth++;
      else if (css[i] === '}') depth--;
    }
    out.push(css.slice(start, i - 1));
  }
  return out;
}

/** A selector that reaches every element of every page: `*`, or `html`/`body`/`:root` with nothing to narrow them. */
const UNSCOPED = /^(?:(?:html|body|:root)\s*>?\s*)*\*$/;

function unscoped(sheets: [string, string][]): string[] {
  const wrong: string[] = [];
  for (const [file, css] of sheets) {
    for (const block of printBlocks(css)) {
      for (const r of rules(block)) for (const sel of r.sel) if (UNSCOPED.test(sel)) wrong.push(`${file}: ${sel}`);
    }
  }
  return wrong;
}

describe('print rules say when they apply', () => {
  it('no stylesheet hides every element of every page when printing', () => {
    expect(unscoped(allCss())).toEqual([]);
  });

  it('the scan finds the spare key print rule', () => {
    const sheet = allCss().find(([f]) => f.endsWith('sparekey.css'));
    expect(sheet).toBeDefined();
    expect(printBlocks(sheet![1]).join('')).toMatch(/body:has\(\.spare-key-print\) \*/);
  });

  it('catches each unscoped shape and passes a scoped one', () => {
    const css = (sel: string) => `@media print { ${sel} { visibility: hidden !important; } }`;
    expect(unscoped([
      ['a.css', css('body *')],
      ['b.css', css('*')],
      ['c.css', css('html body *')],
      ['d.css', css(':root *, .x')],
      ['e.css', css('body > *')],
      ['f.css', css('body:has(.spare-key-print) *')],
      ['g.css', '@media screen { body * { color: red; } }'],
      ['h.css', css('.sheet *')],
    ])).toEqual(['a.css: body *', 'b.css: *', 'c.css: html body *', 'd.css: :root *', 'e.css: body > *']);
  });
});

import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

// Read as text through a function, so the bundler doesn't turn the URL into an asset link (see Nav.css.test.ts).
const read = (rel: string) => readFileSync(new URL(rel, import.meta.url), 'utf8');
const css = read('./machineCheck.css');

describe('machineCheck.css', () => {
  it("stacks a row's meter under its name and word when the three don't fit side by side, as with a phone's text at 200%", () => {
    // The row's columns have floors in rem (the name 5.5rem, the meter 3rem), so large text makes them wider than a
    // phone. The rows are a container, and below 16rem of them the meter takes a line of its own (text-scale.spec.ts).
    expect(css).toMatch(/\.mc__rows\s*\{[^}]*container-type: inline-size;/);
    const narrow = /@container \(width < 16rem\)\s*\{([^]*?)\n\}/.exec(css)?.[1] ?? '';
    expect(narrow).toMatch(/\.mc__row\s*\{[^}]*grid-template-columns: minmax\(0, 1fr\) auto;/);
    expect(narrow).toMatch(/\.mc__row > \.pace-meter\s*\{[^}]*grid-column: 1 \/ -1;[^}]*grid-row: 2;/);
  });
});

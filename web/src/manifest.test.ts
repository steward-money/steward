import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

// The path goes through a plain variable so the bundler doesn't turn the URL into an asset link.
const at = (rel: string) => new URL(rel, import.meta.url);
const root = (p: string) => at('../' + p);
const m = JSON.parse(readFileSync(root('public/manifest.webmanifest'), 'utf8'));
/** The width and height in a PNG's IHDR chunk. */
const size = (file: URL) => {
  const b = readFileSync(file);
  const v = new DataView(b.buffer, b.byteOffset, b.byteLength);
  return `${v.getUint32(16)}x${v.getUint32(20)}`;
};

describe('the manifest', () => {
  it('has an id, a description and two screenshots whose files exist at their stated sizes', () => {
    expect(m.id).toBe('/');
    expect(m.description).toBe("Your household's money, kept on your own computer.");
    expect(m.screenshots).toHaveLength(2);
    expect(m.screenshots.map((s: { form_factor?: string }) => s.form_factor)).toEqual(['wide', undefined]);
    for (const s of m.screenshots as { src: string; sizes: string; type: string }[]) {
      expect(s.type).toBe('image/png');
      expect(size(root(`public${s.src}`)), s.src).toBe(s.sizes);
      expect(readFileSync(root(`public${s.src}`)).length, s.src).toBeLessThan(200 * 1024);
    }
  });
});

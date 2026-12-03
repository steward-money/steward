import { render } from '@testing-library/react';
import fc from 'fast-check';
import jsQR from 'jsqr';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { QrCode, qrMatrix } from './QrCode';

const PX = 4;
const QUIET = 4;

/** Draws the matrix at 4 px a module, with a quiet zone, into RGBA and reads it back with jsQR. */
function decode(m: boolean[][]): string | null {
  const side = (m.length + QUIET * 2) * PX;
  const data = new Uint8ClampedArray(side * side * 4).fill(255);
  m.forEach((row, y) =>
    row.forEach((dark, x) => {
      if (!dark) return;
      for (let dy = 0; dy < PX; dy++)
        for (let dx = 0; dx < PX; dx++) {
          const i = (((y + QUIET) * PX + dy) * side + (x + QUIET) * PX + dx) * 4;
          data[i] = data[i + 1] = data[i + 2] = 0;
        }
    }),
  );
  return jsQR(data, side, side)?.data ?? null;
}

afterEach(() => vi.restoreAllMocks());

describe('QrCode', () => {
  it('reads back exactly the text it was given', () => {
    fc.assert(
      fc.property(fc.stringMatching(/^[A-Za-z0-9_-]{43}$/), fc.stringMatching(/^[a-z0-9]{4,12}$/), (token, tail) => {
        const text = `https://steward.${tail}.ts.net/join#${token}`;
        expect(decode(qrMatrix(text))).toBe(text);
      }),
      { numRuns: 50 },
    );
  });

  it('is ink on white with a quiet zone, in dark mode too', () => {
    document.documentElement.setAttribute('data-theme', 'dark');
    const { container } = render(<QrCode text="https://steward.a.ts.net/join#x" label="Join code" />);
    const n = qrMatrix('https://steward.a.ts.net/join#x').length;
    const svg = container.querySelector('svg')!;
    expect(svg.getAttribute('viewBox')).toBe(`0 0 ${n + 8} ${n + 8}`);
    expect(svg.getAttribute('width')).toBe('176');
    const bg = svg.querySelector('rect')!;
    expect(bg.getAttribute('fill')).toBe('#FFFFFF');
    expect(bg.getAttribute('width')).toBe(String(n + 8));
    const path = svg.querySelector('path')!;
    expect(path.getAttribute('fill')).toBe('#17212A');
    // every dark module sits at least four modules in from the edge
    const coords = [...path.getAttribute('d')!.matchAll(/M(\d+) (\d+)/g)].map((m) => [Number(m[1]), Number(m[2])]);
    expect(coords.length).toBeGreaterThan(0);
    for (const [x, y] of coords) {
      expect(Math.min(x, y)).toBeGreaterThanOrEqual(4);
      expect(Math.max(x, y)).toBeLessThan(n + 4);
    }
    document.documentElement.removeAttribute('data-theme');
  });

  it('names itself for screen readers', () => {
    const { getByRole } = render(<QrCode text="hello" label="Code to join the phone" size={120} />);
    const svg = getByRole('img', { name: 'Code to join the phone' });
    expect(svg.getAttribute('width')).toBe('120');
  });

  it('makes no request', () => {
    const f = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(''));
    const x = vi.spyOn(XMLHttpRequest.prototype, 'open');
    render(<QrCode text="https://steward.a.ts.net/join#x" label="c" />);
    expect(f).not.toHaveBeenCalled();
    expect(x).not.toHaveBeenCalled();
  });
});

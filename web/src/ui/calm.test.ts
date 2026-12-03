// The meter and the machine check are calm: the pace greens only, never a warning or danger colour, even for a weak
// or slow result (spec 7.4; the setup look).
import { describe, expect, it } from 'vitest';
import { readCss, uncomment } from '../test-css';

const has = (f: string) => { try { readCss(f); return true; } catch { return false; } };
const FILES = ['ui/Meter.css', 'ui/machineCheck/machineCheck.css'].filter((f) => has(f));

function hue(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  const max = Math.max(r, g, b);
  const d = max - Math.min(r, g, b);
  if (d === 0) return 0;
  const h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return (h * 60 + 360) % 360;
}

describe('the pace greens', () => {
  it('the meter and the machine check are both checked', () => { expect(FILES).toEqual(['ui/Meter.css', 'ui/machineCheck/machineCheck.css']); });

  it('the meter and the machine check use only the pace greens, never a warning colour', () => {
    for (const f of FILES) {
      const css = uncomment(readCss(f));
      expect(css, f).not.toMatch(/--warn|--danger/);
      for (const [, name, hex] of css.matchAll(/(--pace-\d)\s*:\s*(#[0-9a-fA-F]{6})/g)) {
        const h = hue(hex);
        expect(h, `${f} ${name} ${hex}`).toBeGreaterThanOrEqual(70);
        expect(h, `${f} ${name} ${hex}`).toBeLessThanOrEqual(160);
      }
    }
  });
});

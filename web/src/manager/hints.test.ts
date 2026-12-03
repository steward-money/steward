import { describe, expect, it } from 'vitest';
import { collectHints } from './hints';

const nav = (over: object) => ({ userAgent: '', hardwareConcurrency: 8, ...over }) as unknown as Navigator;

describe('what the browser says about the computer', () => {
  it("a desktop's battery reading is no battery", async () => {
    const h = await collectHints(nav({ getBattery: async () => ({ charging: true, level: 1, chargingTime: 0, dischargingTime: Infinity }) }));
    expect(h.battery).toBe(false);
    expect(h.cores).toBe(8);
  });

  it('a battery that is draining is a laptop', async () => {
    const h = await collectHints(nav({ getBattery: async () => ({ charging: false, level: 0.6, chargingTime: Infinity, dischargingTime: 7000 }) }));
    expect(h.battery).toBe(true);
  });

  it('no Battery API is unknown', async () => {
    expect((await collectHints(nav({}))).battery).toBeNull();
  });

  it('no core count is unknown', async () => {
    expect((await collectHints(nav({ hardwareConcurrency: 0 }))).cores).toBeNull();
  });

  it('reads Windows on ARM from userAgentData', async () => {
    const userAgentData = { getHighEntropyValues: async () => ({ platform: 'Windows', architecture: 'arm' }) };
    const h = await collectHints(nav({ userAgentData, userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X)' }));
    expect([h.os, h.arch]).toEqual(['windows', 'arm']);
  });

  it.each([
    ['Mozilla/5.0 (Windows NT 10.0; Win64; x64)', 'windows', 'x86'],
    ['Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)', 'mac', 'x86'],
    ['Mozilla/5.0 (X11; Linux aarch64)', 'linux', 'arm'],
  ])('falls back to the user agent: %s', async (userAgent, os, arch) => {
    const h = await collectHints(nav({ userAgent }));
    expect([h.os, h.arch]).toEqual([os, arch]);
  });
});

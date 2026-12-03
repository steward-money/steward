import { afterEach, describe, expect, it, vi } from 'vitest';
import { TEST_NOW } from '../test-clock';

// The asleep page (web/public/offline/asleep.html) says when this device last reached Steward. The time is kept in
// this browser's storage only, written when Steward answers.
afterEach(() => { vi.restoreAllMocks(); vi.resetModules(); });

describe('noteReached', () => {
  it('notes the time Steward last answered, at most once a minute, and survives storage that throws', async () => {
    const { noteReached, LAST_SEEN } = await import('./lastSeen');
    const at = (ms: number) => { vi.setSystemTime(TEST_NOW.getTime() + ms); noteReached(); };
    expect(LAST_SEEN).toBe('steward-last-seen');
    at(0);
    expect(localStorage.getItem(LAST_SEEN)).toBe(String(TEST_NOW.getTime()));
    const write = vi.spyOn(Storage.prototype, 'setItem');
    at(30_000);
    at(59_999);
    expect(write).not.toHaveBeenCalled();
    expect(localStorage.getItem(LAST_SEEN)).toBe(String(TEST_NOW.getTime()));
    at(60_000);
    expect(localStorage.getItem(LAST_SEEN)).toBe(String(TEST_NOW.getTime() + 60_000));
    write.mockImplementation(() => { throw new DOMException('The quota has been exceeded.', 'QuotaExceededError'); });
    expect(() => at(180_000)).not.toThrow();
  });
});

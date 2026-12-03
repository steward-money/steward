import { renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { KEEP_OPEN_MS, useKeepOpen } from './keepOpen';

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const visibility = (state: 'visible' | 'hidden') => {
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue(state);
  document.dispatchEvent(new Event('visibilitychange'));
};
const frame = () => new Promise((r) => requestAnimationFrame(() => r(null)));

describe('keeping the window open', () => {
  it('asks once a minute, not oftener', () => { expect(KEEP_OPEN_MS).toBe(60_000); });

  it('asks while the tab is visible and stops while it is hidden', async () => {
    const f = vi.fn(async (_path: string) => new Response('{"who":null}', { status: 200 }));
    vi.stubGlobal('fetch', f);
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
    const { unmount } = renderHook(() => useKeepOpen(5));
    await vi.waitFor(() => expect(f.mock.calls.length).toBeGreaterThanOrEqual(2));
    expect(f.mock.calls.every((c) => c[0] === '/api/busy')).toBe(true);
    visibility('hidden');
    const seen = f.mock.calls.length;
    await frame();
    await frame();
    expect(f.mock.calls.length).toBe(seen);
    visibility('visible');
    await vi.waitFor(() => expect(f.mock.calls.length).toBeGreaterThan(seen));
    unmount();
  });
});

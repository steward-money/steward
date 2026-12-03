import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// The module keeps the browser's event in module scope, so each test loads a fresh copy.
async function fresh() {
  vi.resetModules();
  const m = await import('./install');
  m.captureInstall();
  return m;
}
const offer = (outcome: 'accepted' | 'dismissed' = 'accepted') => {
  const e = Object.assign(new Event('beforeinstallprompt', { cancelable: true }), {
    prompt: vi.fn(async () => {}), userChoice: Promise.resolve({ outcome }),
  });
  act(() => { window.dispatchEvent(e); });
  return e;
};
const standalone = (on: boolean) => vi.stubGlobal('matchMedia', (q: string) => ({ matches: on && q.includes('standalone'), media: q }));

beforeEach(() => standalone(false));
afterEach(() => vi.unstubAllGlobals());

describe('install', () => {
  it("keeps the browser's install event and offers it once", async () => {
    const { useInstall } = await fresh();
    const { result } = renderHook(() => useInstall());
    expect(result.current.can).toBe(false);
    const e = offer();
    expect(e.defaultPrevented).toBe(true);
    expect(result.current.can).toBe(true);
    let outcome = '';
    await act(async () => { outcome = await result.current.install(); });
    expect(outcome).toBe('accepted');
    expect(e.prompt).toHaveBeenCalledTimes(1);
  });

  it('spends the event after a dismissal: no second prompt, and the button goes away', async () => {
    const { useInstall } = await fresh();
    const { result } = renderHook(() => useInstall());
    const e = offer('dismissed');
    let first = '';
    await act(async () => { first = await result.current.install(); });
    expect(first).toBe('dismissed');
    expect(result.current.can).toBe(false);
    let second = '';
    await act(async () => { second = await result.current.install(); });
    expect(second).toBe('dismissed');
    expect(e.prompt).toHaveBeenCalledTimes(1);
  });

  it('answers dismissed when the browser refuses the prompt', async () => {
    const { useInstall } = await fresh();
    const { result } = renderHook(() => useInstall());
    const e = offer();
    e.prompt.mockRejectedValueOnce(new Error('InvalidStateError'));
    let outcome = '';
    await act(async () => { outcome = await result.current.install(); });
    expect(outcome).toBe('dismissed');
    expect(result.current.can).toBe(false);
  });

  it('says installed after appinstalled, and offers nothing in an installed window', async () => {
    const { useInstall } = await fresh();
    const { result } = renderHook(() => useInstall());
    offer();
    act(() => { window.dispatchEvent(new Event('appinstalled')); });
    expect(result.current).toMatchObject({ can: false, installed: true });

    standalone(true);
    const again = await fresh();
    const inWindow = renderHook(() => again.useInstall());
    offer();
    expect(inWindow.result.current).toMatchObject({ can: false, installed: false });
  });
});

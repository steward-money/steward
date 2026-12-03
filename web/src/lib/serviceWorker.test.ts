import { afterEach, describe, expect, it, vi } from 'vitest';

// The page's CSP requires Trusted Types (require-trusted-types-for 'script'; trusted-types celebrate sw), and a service
// worker's address is a script URL, so it goes to register() only through the policy named sw, which makes '/sw.js'
// and nothing else.
type Rules = { createScriptURL: (url: string) => string };

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
});

function serviceWorkers() {
  const register = vi.fn(async () => ({}));
  vi.stubGlobal('navigator', { ...navigator, serviceWorker: { register } });
  return register;
}

describe('registerServiceWorker', () => {
  it('registers /sw.js through the sw policy, which refuses any other address', async () => {
    const register = serviceWorkers();
    const made: { name: string; rules: Rules }[] = [];
    vi.stubGlobal('trustedTypes', {
      createPolicy: (name: string, rules: Rules) => {
        made.push({ name, rules });
        return { createScriptURL: (url: string) => ({ trusted: rules.createScriptURL(url) }) };
      },
    });
    const { registerServiceWorker, SW_POLICY } = await import('./serviceWorker');
    registerServiceWorker();
    expect(SW_POLICY).toBe('sw');
    expect(made.map((p) => p.name)).toEqual(['sw']);
    expect(register).toHaveBeenCalledWith({ trusted: '/sw.js' }, { scope: '/' });
    for (const other of ['/assets/app.js', 'https://example.com/sw.js', '/sw.js?x', 'data:text/javascript,1']) {
      expect(() => made[0].rules.createScriptURL(other), other).toThrow(TypeError);
    }
  });

  it('still registers where the browser has no Trusted Types', async () => {
    const register = serviceWorkers();
    vi.stubGlobal('trustedTypes', undefined);
    const { registerServiceWorker } = await import('./serviceWorker');
    registerServiceWorker();
    expect(register).toHaveBeenCalledWith('/sw.js', { scope: '/' });
  });

  it('does nothing where there are no service workers', async () => {
    vi.stubGlobal('navigator', { ...navigator, serviceWorker: undefined });
    const createPolicy = vi.fn();
    vi.stubGlobal('trustedTypes', { createPolicy });
    const { registerServiceWorker } = await import('./serviceWorker');
    expect(() => registerServiceWorker()).not.toThrow();
    expect(createPolicy).not.toHaveBeenCalled();
  });
});

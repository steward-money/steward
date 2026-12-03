// Simple install spec C9: web/public/sw.js, run here against a fake worker scope, caches and fetch. The worker keeps
// only the two offline pages and their files, writes nothing at run time, and answers a navigation it can't complete
// with the page for where it runs: on this computer, Steward isn't running; anywhere else, its computer isn't answering.
import { readFileSync } from 'node:fs';
import { describe, expect, it, vi } from 'vitest';

// The path goes through a function so the bundler doesn't turn the URL into an asset link (as in entryGraph.test.ts).
const at = (rel: string) => new URL(rel, import.meta.url);
const SOURCE = readFileSync(at('../public/sw.js'), 'utf8');
const OFFLINE_FILES = ['/offline/not-running.html', '/offline/asleep.html', '/offline/offline.css', '/offline/offline.js', '/favicon.svg'];

type Handler = (event: FakeEvent) => void;
type FakeRequest = { url: string; method: string; mode: string };
type FakeEvent = { request?: FakeRequest; waitUntil: (p: Promise<unknown>) => void; respondWith: (p: Promise<unknown>) => void };
type Reply = { status: number; from: string };

/** Runs sw.js on a fresh scope at `origin`. `network` answers fetch: a status, or 'down' for a failed connection. */
function worker(origin = 'http://localhost:8441', network: number | 'down' = 200, names: string[] = []) {
  const handlers: Record<string, Handler> = {};
  const stored = new Map<string, Reply>();
  const cache = {
    addAll: vi.fn(async (files: string[]) => { files.forEach((f) => stored.set(f, { status: 200, from: `cache ${f}` })); }),
    put: vi.fn(),
    add: vi.fn(),
  };
  const caches = {
    names: [...names],
    open: vi.fn(async () => cache),
    keys: vi.fn(async () => caches.names),
    delete: vi.fn(async (name: string) => { caches.names = caches.names.filter((n) => n !== name); return true; }),
    match: vi.fn(async (key: string) => stored.get(key)),
  };
  const fetch = vi.fn(async (r: FakeRequest) => {
    if (network === 'down') throw new TypeError('Failed to fetch');
    return { status: network, from: `network ${r.url}` } satisfies Reply;
  });
  const self = {
    location: new URL('/sw.js', origin),
    addEventListener: (type: string, h: Handler) => { handlers[type] = h; },
    skipWaiting: vi.fn(async () => {}),
    clients: { claim: vi.fn(async () => {}) },
  };
  new Function('self', 'caches', 'fetch', SOURCE)(self, caches, fetch);

  /** Dispatches one event and waits for what the worker asked to wait on; `answer` is respondWith's reply, if any. */
  async function dispatch(type: string, request?: FakeRequest) {
    const waits: Promise<unknown>[] = [];
    let answer: Promise<unknown> | undefined;
    handlers[type]({ request, waitUntil: (p) => { waits.push(p); }, respondWith: (p) => { answer = p; } });
    await Promise.all(waits);
    return answer === undefined ? undefined : ((await answer) as Reply);
  }
  const get = (path: string, mode = 'no-cors') => dispatch('fetch', { url: new URL(path, origin).href, method: 'GET', mode });
  const navigate = (path: string) => get(path, 'navigate');
  return { self, cache, caches, fetch, dispatch, get, navigate };
}

async function installed(origin?: string, network?: number | 'down') {
  const w = worker(origin, network);
  await w.dispatch('install');
  return w;
}

describe('the service worker', () => {
  it('caches only the offline files, once, at install', async () => {
    const w = await installed();
    expect(w.caches.open).toHaveBeenCalledWith('steward-offline-v1');
    expect(w.cache.addAll).toHaveBeenCalledTimes(1);
    expect(w.cache.addAll).toHaveBeenCalledWith(OFFLINE_FILES);
    expect(w.self.skipWaiting).toHaveBeenCalled();
  });

  it('never writes a response to the cache', async () => {
    for (const network of [200, 502, 503, 504, 'down'] as const) {
      const w = await installed('http://localhost:8441', network);
      await w.navigate('/b/ours/transactions');
      for (const f of OFFLINE_FILES) await w.get(f);
      await w.get('/api/b/ours/accounts');
      await w.get('/assets/app-abc123.js');
      await w.dispatch('activate');
      expect(w.cache.put).not.toHaveBeenCalled();
      expect(w.cache.add).not.toHaveBeenCalled();
      expect(w.cache.addAll).toHaveBeenCalledTimes(1);
    }
  });

  it('serves the offline files from its cache', async () => {
    const w = await installed('http://localhost:8441', 'down');
    expect(await w.get('/offline/offline.css')).toEqual({ status: 200, from: 'cache /offline/offline.css' });
    expect(w.fetch).not.toHaveBeenCalled();
  });

  it('leaves API, asset and other requests to the browser', async () => {
    const w = await installed();
    for (const path of ['/api/x', '/assets/a.js', '/favicon-32.png', 'https://example.com/offline/offline.css']) {
      expect(await w.get(path), path).toBeUndefined();
    }
    expect(await w.dispatch('fetch', { url: 'http://localhost:8441/offline/offline.js', method: 'POST', mode: 'cors' })).toBeUndefined();
    expect(w.fetch).not.toHaveBeenCalled();
  });

  it('passes a successful navigation through untouched', async () => {
    const w = await installed();
    expect(await w.navigate('/b/ours/transactions')).toEqual({ status: 200, from: 'network http://localhost:8441/b/ours/transactions' });
    const missing = await installed('http://localhost:8441', 404);
    expect(await missing.navigate('/nowhere')).toEqual({ status: 404, from: 'network http://localhost:8441/nowhere' });
  });

  it.each([502, 503, 504])('a %i navigation gets the offline page', async (status) => {
    const w = await installed('https://steward.tail1234.ts.net', status);
    expect(await w.navigate('/')).toEqual({ status: 200, from: 'cache /offline/asleep.html' });
  });

  it("on this computer a failed navigation says Steward isn't running", async () => {
    for (const origin of ['http://localhost:8441', 'http://127.0.0.1:8441', 'http://[::1]:8441']) {
      const w = await installed(origin, 'down');
      expect(await w.navigate('/b/ours/transactions'), origin).toEqual({ status: 200, from: 'cache /offline/not-running.html' });
    }
  });

  it('elsewhere a failed navigation says the computer is not answering', async () => {
    const w = await installed('https://steward.tail1234.ts.net', 'down');
    expect(await w.navigate('/b/ours/transactions')).toEqual({ status: 200, from: 'cache /offline/asleep.html' });
  });

  it('drops older steward caches on activate', async () => {
    const w = worker('http://localhost:8441', 200, ['steward-offline-v0', 'steward-offline-v1', 'steward-old', 'someone-else']);
    await w.dispatch('activate');
    expect(w.caches.names).toEqual(['steward-offline-v1', 'someone-else']);
    expect(w.self.clients.claim).toHaveBeenCalled();
  });
});

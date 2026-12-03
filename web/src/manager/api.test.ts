import { afterEach, describe, expect, it, vi } from 'vitest';
import { ManagerError, managerFetch, setManagerToken } from './api';

afterEach(() => { vi.unstubAllGlobals(); setManagerToken(null); });

describe('the manager client', () => {
  it('sends the code with every request and reads an error code', async () => {
    const f = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ tag: 'v0.1.2', docker: true }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ error: 'existing' }), { status: 409 }));
    vi.stubGlobal('fetch', f);
    setManagerToken('the-code');
    await expect(managerFetch('/api/state')).resolves.toEqual({ tag: 'v0.1.2', docker: true });
    expect(new Headers(f.mock.calls[0][1].headers).get('X-Steward-Setup-Token')).toBe('the-code');
    const err = await managerFetch('/api/start', { method: 'POST' }).catch((e) => e);
    expect(err).toBeInstanceOf(ManagerError);
    expect(err).toMatchObject({ status: 409, code: 'existing' });
    expect(new Headers(f.mock.calls[1][1].headers).get('X-Steward-Setup-Token')).toBe('the-code');
  });

  it('reads an answer that is not JSON as an error with its status', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('<html>', { status: 502 })));
    await expect(managerFetch('/api/state')).rejects.toMatchObject({ status: 502 });
  });
});

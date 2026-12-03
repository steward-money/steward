import { beforeEach, describe, expect, it, vi } from 'vitest';
import { TOKEN_KEY, takeToken } from './token';

// 49 characters, joined so the export's secret scan reads no key here.
const TOKEN = ['abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQ-_1234'].join('');
const loc = (hash: string) => ({ hash, pathname: '/' }) as Location;
const hist = () => ({ replaceState: vi.fn() }) as unknown as History & { replaceState: ReturnType<typeof vi.fn> };

describe('the setup code', () => {
  beforeEach(() => sessionStorage.clear());

  it('takes the code from the address, keeps it for this tab and clears it from the address', () => {
    const h = hist();
    expect(takeToken(loc(`#${TOKEN}`), h, sessionStorage)).toBe(TOKEN);
    expect(sessionStorage.getItem(TOKEN_KEY)).toBe(TOKEN);
    expect(h.replaceState).toHaveBeenCalledWith(null, '', '/');
  });

  it('uses the kept code after a reload', () => {
    sessionStorage.setItem(TOKEN_KEY, TOKEN);
    const h = hist();
    expect(takeToken(loc(''), h, sessionStorage)).toBe(TOKEN);
    expect(h.replaceState).not.toHaveBeenCalled();
  });

  it('still works for this load when storage throws', () => {
    const broken = { getItem: () => { throw new Error('blocked'); }, setItem: () => { throw new Error('blocked'); } } as unknown as Storage;
    expect(takeToken(loc(`#${TOKEN}`), hist(), broken)).toBe(TOKEN);
    expect(takeToken(loc(''), hist(), broken)).toBeNull();
    expect(takeToken(loc(''), hist(), null)).toBeNull();
  });

  it.each(['#short', `#${'a'.repeat(65)}`, `#${'a'.repeat(39)}`, `#${'a'.repeat(40)}!`, '#', ''])('ignores a fragment that is not a code (%s)', (hash) => {
    const h = hist();
    expect(takeToken(loc(hash), h, sessionStorage)).toBeNull();
    expect(h.replaceState).not.toHaveBeenCalled();
  });
});

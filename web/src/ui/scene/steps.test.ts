import { afterEach, describe, expect, it, vi } from 'vitest';
import { noteFromManager, openedByManager, stepCaption, STEPS_TOTAL } from './steps';

afterEach(() => { vi.restoreAllMocks(); sessionStorage.clear(); });

describe('the manager steps', () => {
  it('counts six steps', () => {
    expect(STEPS_TOTAL).toBe(6);
    expect(stepCaption(3)).toBe('Step 3 of 6');
  });

  it('remembers the manager for this tab and survives storage that throws', () => {
    expect(openedByManager()).toBe(false);
    noteFromManager('?other=1');
    expect(openedByManager()).toBe(false);
    noteFromManager('?from=manager');
    expect(openedByManager()).toBe(true);
    noteFromManager('');                       // a later address without it does not forget
    expect(openedByManager()).toBe(true);

    sessionStorage.clear();
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
    expect(() => noteFromManager('?from=manager')).not.toThrow();
    expect(openedByManager()).toBe(false);
  });
});

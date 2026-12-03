// When Steward's setup window (the manager) opens setup, it is the first two of six steps; the pages after it count on.
// The tab remembers it, since the address loses `?from=manager` once the account is made.
export const STEPS_TOTAL = 6;
export const stepCaption = (n: number) => `Step ${n} of ${STEPS_TOTAL}`;

const KEY = 'steward-setup-steps';

export function noteFromManager(search: string): void {
  try {
    if (new URLSearchParams(search).get('from') === 'manager') sessionStorage.setItem(KEY, 'manager');
  } catch { /* storage blocked: the steps are just not counted */ }
}

export function openedByManager(): boolean {
  try { return sessionStorage.getItem(KEY) === 'manager'; } catch { return false; }
}

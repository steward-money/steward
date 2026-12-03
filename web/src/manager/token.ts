// The setup window's code arrives in the address's fragment (the terminal prints http://127.0.0.1:8425/#<code>). A
// fragment is never sent to a server or in a Referer. It is kept for this tab and taken off the address bar.
export const TOKEN_KEY = 'steward-setup-token';
const SHAPE = /^[A-Za-z0-9_-]{40,64}$/;

export function takeToken(loc: Location, hist: History, store: Storage | null): string | null {
  const fromAddress = loc.hash.slice(1);
  if (SHAPE.test(fromAddress)) {
    try { store?.setItem(TOKEN_KEY, fromAddress); } catch { /* blocked: the code lasts this load only */ }
    hist.replaceState(null, '', loc.pathname);
    return fromAddress;
  }
  try {
    const kept = store?.getItem(TOKEN_KEY) ?? null;
    return kept !== null && SHAPE.test(kept) ? kept : null;
  } catch {
    return null;
  }
}

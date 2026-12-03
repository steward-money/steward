// Simple install spec C9: the service worker (public/sw.js) that shows a page of Steward's own when Steward can't be
// reached. The page's CSP requires Trusted Types, and register() takes a script URL, so the address goes through this
// one named policy (TRUSTED_TYPES_POLICIES in steward/api/headers.py), which makes '/sw.js' and nothing else.
export const SW_POLICY = 'sw';
const WORKER = '/sw.js';

type ScriptPolicy = { createScriptURL: (url: string) => unknown };
type TrustedTypes = { createPolicy: (name: string, rules: { createScriptURL: (url: string) => string }) => ScriptPolicy };

const onlyWorker = (url: string) => {
  if (url !== WORKER) throw new TypeError("Not Steward's service worker.");
  return url;
};

/** Registers the worker for the whole site. Called once a page, after load, in a built app only (main.tsx). */
export function registerServiceWorker(): void {
  const workers = navigator.serviceWorker;   // absent outside a secure context (https or localhost)
  if (!workers) return;
  const tt = (window as unknown as { trustedTypes?: TrustedTypes }).trustedTypes;
  // A TrustedScriptURL where the browser has Trusted Types; register() takes it as it takes a string.
  const url = (tt ? tt.createPolicy(SW_POLICY, { createScriptURL: onlyWorker }).createScriptURL(WORKER) : onlyWorker(WORKER)) as string;
  // Without the worker the app works as before; only the offline pages are missing.
  workers.register(url, { scope: '/' }).catch(() => {});
}

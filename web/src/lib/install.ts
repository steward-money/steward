import { useSyncExternalStore } from 'react';

type Prompt = Event & { prompt: () => Promise<void>; userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }> };
type Snap = { can: boolean; installed: boolean };

let event: Prompt | null = null;
let installed = false;
let snap: Snap = { can: false, installed: false };
const subs = new Set<() => void>();
const standalone = () => typeof matchMedia === 'function' && matchMedia('(display-mode: standalone)').matches;
const publish = () => {
  snap = { can: event !== null && !standalone(), installed };
  subs.forEach((f) => f());
};

/** Keeps the browser's install offer for the welcome's button. Called once, before render. */
export function captureInstall(): void {
  addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); event = e as Prompt; publish(); });
  addEventListener('appinstalled', () => { event = null; installed = true; publish(); });
}

const subscribe = (f: () => void) => { subs.add(f); return () => { subs.delete(f); }; };
const install = async (): Promise<'accepted' | 'dismissed'> => {
  const e = event;
  if (!e) return 'dismissed';
  // A browser's install event can be prompted only once: spend it, whatever the outcome.
  event = null;
  publish();
  try {
    await e.prompt();
    return (await e.userChoice).outcome;
  } catch {
    return 'dismissed';
  }
};

export function useInstall(): Snap & { install: typeof install } {
  const s = useSyncExternalStore(subscribe, () => snap);
  return { ...s, install };
}

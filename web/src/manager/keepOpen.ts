import { useEffect } from 'react';
import { managerFetch } from './api';

export const KEEP_OPEN_MS = 60_000;

/** While this tab is visible, asks the manager something every minute, which counts as use: the window closes itself
 *  after 15 minutes without any. A hidden tab asks nothing, so a tab left in the background doesn't hold the window. */
export function useKeepOpen(everyMs: number = KEEP_OPEN_MS): void {
  useEffect(() => {
    let id: number | null = null;
    const ask = () => { managerFetch('/api/busy').catch(() => { /* a closed window is said by the page */ }); };
    const sync = () => {
      if (document.visibilityState === 'visible') {
        if (id === null) id = window.setInterval(ask, everyMs);
      } else if (id !== null) {
        window.clearInterval(id);
        id = null;
      }
    };
    sync();
    document.addEventListener('visibilitychange', sync);
    return () => {
      document.removeEventListener('visibilitychange', sync);
      if (id !== null) window.clearInterval(id);
    };
  }, [everyMs]);
}

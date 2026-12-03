import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Button } from '../ui/Button';
import { ManagerError, isBusy, isUnfinished, managerFetch } from './api';
import * as C from './copy';

const POLL_MS = 2000;
// The resume of an update or a restore that waits to be finished: the one change the manager takes then, besides Stop.
const RESUME: Record<string, string> = { update: '/api/update/resume', restore: '/api/restore/resume' };

type Held = { kind: 'busy' | 'unfinished'; who: string | null };

/** Every screen's way to POST, PUT or DELETE a change that takes the manager's claim. A busy answer sets `busyLine`
 *  (render it where the screen's other status lines go), naming what holds the claim; an unfinished answer sets it to
 *  the update or the restore that waits to be finished, with the one button that finishes it. Either way it still
 *  throws, so the caller's catch runs as before (isHeldBack says not to show a failure line too). The line follows
 *  /api/busy, asked every `pollMs`, and goes once nothing holds the claim and nothing waits, or once a change is
 *  answered. `finishButton(who)` is that same button, for a screen whose own line already says an update or a restore
 *  waits to be finished (Phone's waiting line): pressed, it posts the resume and leaves the saying to that line. The
 *  guard in busy.test.ts fails for a change call that skips this. */
export function useChange(pollMs = POLL_MS): {
  change: typeof managerFetch; busyLine: ReactNode; finishButton: (who: string | null | undefined) => ReactNode;
} {
  const [held, setHeld] = useState<Held | null>(null);
  const [finishing, setFinishing] = useState(false);
  const change = useCallback(async <T,>(path: string, init: RequestInit = {}): Promise<T> => {
    try {
      const answer = await managerFetch<T>(path, init);
      setHeld(null);
      return answer;
    } catch (e) {
      const who = (e instanceof ManagerError && e.who) || null;
      if (isBusy(e)) setHeld({ kind: 'busy', who });
      else if (isUnfinished(e)) setHeld({ kind: 'unfinished', who });
      throw e;
    }
  }, []);
  const holding = held !== null;
  useEffect(() => {
    if (!holding) return;
    let live = true;
    const id = window.setInterval(() => {
      managerFetch<{ who: string | null; unfinished?: string | null }>('/api/busy').then((b) => {
        if (!live) return;
        if (b.who) setHeld({ kind: 'busy', who: b.who });
        else if (b.unfinished) setHeld({ kind: 'unfinished', who: b.unfinished });
        else setHeld(null);
      }, () => { /* the next look tries again */ });
    }, pollMs);
    return () => { live = false; window.clearInterval(id); };
  }, [holding, pollMs]);

  // `sayIt`: the busy line says the resume runs until it is over; off where the screen's own line says it.
  async function finish(who: string, sayIt: boolean) {
    setFinishing(true);
    try {
      await change(RESUME[who]!, { method: 'POST' });
      if (sayIt) setHeld({ kind: 'busy', who });    // its resume holds the claim now; the line goes once it is over
    } catch { /* the line says what the manager answered */ }
    setFinishing(false);
  }
  const finishable = (who: string | null | undefined) => (who && who in C.FINISH_WHO && who in RESUME ? who : null);
  const button = (who: string, sayIt: boolean) => (
    <div className="manager-actions"><Button busy={finishing} onClick={() => void finish(who, sayIt)}>{C.FINISH_WHO[who]}</Button></div>
  );

  let busyLine: ReactNode = null;
  if (held?.kind === 'busy') busyLine = <p role="alert" className="manager-error">{C.busyLine(held.who)}</p>;
  else if (held?.kind === 'unfinished') {
    const who = finishable(held.who);
    busyLine = (
      <>
        <p role="alert" className="manager-error">{C.unfinishedLine(held.who)}</p>
        {who && button(who, true)}
      </>
    );
  }
  // One Finish only: none here while the busy line has its own.
  const finishButton = (who: string | null | undefined) => {
    const w = finishable(who);
    return w && held?.kind !== 'unfinished' ? button(w, false) : null;
  };
  return { change, busyLine, finishButton };
}

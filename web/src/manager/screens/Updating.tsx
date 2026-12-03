import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Button } from '../../ui/Button';
import { CopyButton } from '../../ui/CopyButton';
import { DrawnCheck } from '../../ui/scene/DrawnCheck';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { useChange } from '../busy';
import { managerFetch, UPDATE_ENDED, type Phase, type UpdateProgress } from '../api';
import * as C from '../copy';

const POLL_MS = 1000;
const RESUME_GRACE = 3;        // polls that may still show the stuck update after Try again, before it is called stuck again
const ORDER: Phase[] = ['checking', 'downloading', 'stopping', 'backing_up', 'switching', 'starting', 'done'];

type Line = { id: string; text: string; done: boolean };

// The lines the update has reached, in order: each stays once it is done.
function linesFor(step: number, got: number, total: number, to: string | null, pruned: number): Line[] {
  const out: Line[] = [{ id: 'check', text: step >= 1 ? C.CHECKED : C.CHECKING, done: step >= 1 }];
  if (step >= 1) out.push({ id: 'download', text: step >= 2 ? C.downloaded(total) : C.downloading(got, total), done: step >= 2 });
  if (step >= 2) out.push({ id: 'backup', text: step >= 4 ? C.BACKED_UP : C.BACKING_UP, done: step >= 4 });
  if (step >= 4) out.push({ id: 'move', text: C.MOVING, done: step >= 5 });
  if (step >= 5) out.push({ id: 'start', text: step >= 6 && to ? C.startedVersion(to) : C.STARTING_UP, done: step >= 6 });
  if (step >= 6 && pruned > 0) out.push({ id: 'pruned', text: C.PRUNED, done: true });
  return out;
}

export function Updating({ pollMs = POLL_MS, onClose }: { pollMs?: number; onClose: () => void }) {
  const [progress, setProgress] = useState<UpdateProgress | null>(null);
  const [round, setRound] = useState(0);
  const [busy, setBusy] = useState(false);
  const { change, busyLine } = useChange();
  const total = useRef(0);                   // the size of the download, kept: the manager forgets it once the update is over
  const grace = useRef(0);

  const phase = progress?.phase ?? null;
  const ended = progress !== null && !progress.running && phase !== null && (UPDATE_ENDED.includes(phase) || phase === 'stuck')
    && !(phase === 'stuck' && grace.current > 0);

  useEffect(() => {
    if (ended) return;
    let live = true;
    const ask = () => {
      managerFetch<UpdateProgress>('/api/update/progress').then((p) => {
        if (!live) return;
        if (p.download[1] > total.current) total.current = p.download[1];
        if (grace.current > 0) grace.current = p.phase === 'stuck' && !p.running ? grace.current - 1 : 0;
        setProgress(p);
      }, () => { /* the next poll tries again */ });
    };
    ask();
    const id = window.setInterval(ask, pollMs);
    return () => { live = false; window.clearInterval(id); };
  }, [round, ended, pollMs]);

  async function again() {
    setBusy(true);
    try {
      await change('/api/update/resume', { method: 'POST' });
      grace.current = RESUME_GRACE;
      setRound((r) => r + 1);
    } catch { /* still where it was: the button is there to press again */ }
    setBusy(false);
  }

  const error = progress?.error ?? null;
  const settled = ended && phase !== null;
  let message: ReactNode = null;
  if (settled && phase === 'rolled_back') message = C.rolledBack(progress?.from ?? '');
  else if (settled && phase === 'stuck') message = C.STUCK;
  else if (settled && phase === 'abandoned' && error === 'not_signed') {
    const [before = '', after = ''] = C.UPDATE_ERRORS.not_signed.split(C.NOT_SIGNED_LINK);
    message = <>{before}<a href={C.RELEASES} target="_blank" rel="noopener noreferrer">{C.NOT_SIGNED_LINK}</a>{after}</>;
  } else if (settled && phase === 'abandoned' && error) message = C.UPDATE_ERRORS[error] || null;
  const said = settled && (phase === 'rolled_back' || phase === 'stuck') ? progress?.lines ?? [] : [];

  // An answer that still shows the last update's end while the next one starts is not an end: it reads as the first step.
  const rolling = phase === 'rolling_back';
  const step = phase === null || !ORDER.includes(phase) || (phase === 'done' && !settled) ? 0 : ORDER.indexOf(phase);
  const lines = !rolling && (phase === null || ORDER.includes(phase) || !settled) && phase !== 'stuck'
    ? linesFor(step, progress?.download[0] ?? 0, total.current, progress?.to ?? null, progress?.pruned ?? 0) : [];
  const shown: Line[] = rolling ? [{ id: 'back', text: C.ROLLING_BACK, done: false }] : lines;

  return (
    <SetupFrame scene={<SetupScene light={settled && phase === 'done' ? 'warming' : 'dark'} />} caption={C.HERE} heading={C.UPDATING} headingId="manager-heading">
      {shown.length > 0 && (
        <ul className="manager-lines">
          {shown.map((l) => (
            <li key={l.id}>
              <span className="manager-mark">
                <DrawnCheck drawn={l.done} />
                {!l.done && <span className="manager-dots" aria-hidden="true"><i /><i /><i /></span>}
              </span>
              {l.text}
            </li>
          ))}
        </ul>
      )}
      {busyLine}
      {message && <p role="alert" className="manager-error">{message}</p>}
      {said.length > 0 && (
        <details className="manager-said">
          <summary>{C.WHAT_STEWARD_SAID}</summary>
          <pre>{said.join('\n')}</pre>
        </details>
      )}
      {!settled && <p className="manager-muted">{C.KEEP_OPEN}</p>}
      {settled && phase === 'done' && (
        <>
          {progress?.window === 'replaced' && <p>{C.WINDOW_REPLACED}</p>}
          {progress?.window !== 'replaced' && progress?.next_line && (
            <>
              <p>{C.NEXT_TIME}</p>
              <pre className="manager-code"><code>{progress.next_line}</code></pre>
              <CopyButton text={progress.next_line} label={C.COPY_LINE} />
            </>
          )}
          <Button variant="quiet" onClick={onClose}>{C.BACK_TO_STEWARD}</Button>
        </>
      )}
      {settled && phase === 'stuck' && <Button busy={busy} onClick={() => void again()}>{C.TRY_AGAIN}</Button>}
      {settled && (phase === 'abandoned' || phase === 'rolled_back') && <Button variant="quiet" onClick={onClose}>{C.BACK_TO_STEWARD}</Button>}
    </SetupFrame>
  );
}

import { useEffect, useRef, useState } from 'react';
import { useHoldableTimer } from '../../lib/useHoldableTimer';
import { Button } from '../../ui/Button';
import { DrawnCheck } from '../../ui/scene/DrawnCheck';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { stepCaption } from '../../ui/scene/steps';
import { useChange } from '../busy';
import { managerFetch, type Progress, type Step } from '../api';
import * as C from '../copy';

const POLL_MS = 1000;
const HOLD_MS = 1500;          // Started stays up this long before the next screen
const WITH_LOG = ['no_answer', 'compose'];

function line(step: Step): string | null {
  const { state } = step;
  switch (step.id) {
    case 'download': return state === 'running' ? C.downloading(step.done_bytes, step.total_bytes) : state === 'done' ? C.downloaded(step.total_bytes) : null;
    case 'check': return state === 'running' ? C.CHECKING : state === 'done' ? C.CHECKED : null;
    case 'start': return state === 'running' ? C.STARTING_UP : state === 'done' ? C.STARTED : null;
  }
}

export function Starting({ pollMs = POLL_MS, holdMs = HOLD_MS, onDone, onExisting, onChooseFolder }: {
  pollMs?: number; holdMs?: number; onDone: () => void; onExisting: () => void; onChooseFolder?: () => void;
}) {
  const [progress, setProgress] = useState<Progress | null>(null);
  const [said, setSaid] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const { change, busyLine } = useChange();
  const [round, setRound] = useState(0);         // each start (the first, Try again, Start again) is a round
  const finished = progress?.finished ?? false;

  // Every second until the run is over; an answer from an earlier round is dropped.
  useEffect(() => {
    if (finished) return;
    let live = true;
    const ask = () => {
      managerFetch<Progress>('/api/progress').then((p) => { if (live) setProgress(p); }, () => { /* the next poll tries again */ });
    };
    ask();
    const id = window.setInterval(ask, pollMs);
    return () => { live = false; window.clearInterval(id); };
  }, [round, finished, pollMs]);

  const error = progress?.error ?? null;
  const stopped = progress?.stopped ?? false;
  const refused = useRef(onExisting);
  refused.current = onExisting;
  useEffect(() => { if (error === 'existing') refused.current(); }, [error]);
  useEffect(() => {
    if (!error || !WITH_LOG.includes(error)) return;
    let live = true;
    managerFetch<{ lines: string[] }>('/api/steward-log').then((r) => { if (live) setSaid(r.lines); }, () => { if (live) setSaid([]); });
    return () => { live = false; };
  }, [error, round]);

  const started = progress?.steps.find((s) => s.id === 'start')?.state === 'done';
  const ready = started && !stopped && !error;
  useHoldableTimer(ready ? round + 1 : null, holdMs, false, onDone);

  async function again() {
    setBusy(true);
    try {
      await change('/api/start', { method: 'POST' });
      setProgress(null);
      setSaid(null);
      setRound((r) => r + 1);
    } catch { /* still where it was: the button is there to press again */ }
    setBusy(false);
  }

  async function stop() {
    setBusy(true);
    try {
      await change('/api/stop', { method: 'POST' });
      setProgress(await managerFetch<Progress>('/api/progress'));
    } catch { /* the poll shows where it is */ }
    setBusy(false);
  }

  const lines = (progress?.steps ?? []).map((s) => ({ s, text: line(s) })).filter((l) => l.text !== null);
  const shownError = error && error !== 'existing' ? C.ERRORS[error] : null;
  // Where backups go: the folder the start made, or the volume, with why the folder wasn't made. No line when none was tried.
  const made = progress?.backups ?? null;
  const why = made && !made.folder && made.problem && made.problem in C.FOLDER_ERRORS ? C.FOLDER_ERRORS[made.problem as keyof typeof C.FOLDER_ERRORS] : '';
  const backupsLine = !made ? null : made.folder ? C.backupsTo(made.folder) : `${C.INSIDE}${why ? ` ${why}` : ''}`;
  return (
    <SetupFrame scene={<SetupScene light={started && !stopped ? 'warming' : 'dark'} />} caption={stepCaption(1)} heading={C.STARTING} headingId="manager-heading">
      {lines.length > 0 && (
        <ul className="manager-lines">
          {lines.map(({ s, text }) => (
            <li key={s.id}>
              <span className="manager-mark">
                <DrawnCheck drawn={s.state === 'done'} />
                {s.state === 'running' && <span className="manager-dots" aria-hidden="true"><i /><i /><i /></span>}
              </span>
              {text}
            </li>
          ))}
        </ul>
      )}
      {shownError && <p role="alert" className="manager-error">{shownError}</p>}
      {shownError && said !== null && said.length > 0 && (
        <details className="manager-said">
          <summary>{C.WHAT_STEWARD_SAID}</summary>
          <pre>{said.join('\n')}</pre>
        </details>
      )}
      {backupsLine && <p className="manager-muted">{backupsLine}</p>}
      {made && !made.folder && onChooseFolder && <Button variant="quiet" onClick={onChooseFolder}>{C.CHOOSE_FOLDER}</Button>}
      {!shownError && !stopped && <p className="manager-muted">{C.FIRST_TIME}</p>}
      {stopped && <p>{C.STOPPED}</p>}
      {busyLine}
      {shownError && <Button busy={busy} onClick={() => void again()}>{C.TRY_AGAIN}</Button>}
      {stopped && <Button busy={busy} onClick={() => void again()}>{C.START_AGAIN}</Button>}
      {!shownError && !stopped && <Button variant="quiet" busy={busy} onClick={() => void stop()}>{C.STOP}</Button>}
    </SetupFrame>
  );
}

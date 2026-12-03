import { useEffect, useRef, useState } from 'react';
import { Button } from '../../ui/Button';
import { MachineCheck } from '../../ui/machineCheck/MachineCheck';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { stepCaption } from '../../ui/scene/steps';
import { ManagerError, managerFetch, type CheckStatus, type RestoreFromView } from '../api';
import * as C from '../copy';
import { collectHints } from '../hints';

const POLL_MS = 1000;
type Link = { kind: 'none' } | { kind: 'opened'; href: string } | { kind: 'already' } | { kind: 'bad' };

// In the first run, Continue opens the account page and then moves on to phone access (`onNext`, with the page's address
// in case nothing opened). Opened again from Steward's own screen it stays here.
export function ThisComputer({ pollMs = POLL_MS, onNext, onRestore }: {
  pollMs?: number; onNext?: (accountHref: string | null) => void; onRestore?: () => void;
}) {
  const [status, setStatus] = useState<CheckStatus | null>(null);
  const [round, setRound] = useState(0);          // the first look, then each Check again, begins a round of polling
  const [link, setLink] = useState<Link>({ kind: 'none' });
  const [busy, setBusy] = useState(false);
  const began = useRef(false);
  const [canRestore, setCanRestore] = useState(false);     // a folder of backups can be chosen here, or one is bound already

  // Where the window can offer a restore on a new computer: a fresh install of its own with no account, or a folder bound.
  useEffect(() => {
    let live = true;
    managerFetch<RestoreFromView>('/api/restore-from').then((v) => { if (live && v && (v.can === true || typeof v.folder === 'string')) setCanRestore(true); }, () => { /* no button */ });
    return () => { live = false; };
  }, []);

  // Once: the browser's hints, then the check unless one is already kept.
  useEffect(() => {
    if (began.current) return;
    began.current = true;
    void (async () => {
      try { await managerFetch('/api/hints', { method: 'POST', body: JSON.stringify(await collectHints()) }); } catch { /* the check goes on without them */ }
      try {
        const s = await managerFetch<CheckStatus>('/api/machine-check');
        setStatus(s);
        if (!s.running && !s.data) {
          await managerFetch('/api/machine-check', { method: 'POST' });
          setStatus({ ...s, running: true });
        }
      } catch { /* the poll asks again */ }
      setRound(1);
    })();
  }, []);

  const timing = status === null || status.running || status.data === null;
  useEffect(() => {
    if (round === 0 || !timing) return;
    let live = true;
    const ask = () => { managerFetch<CheckStatus>('/api/machine-check').then((s) => { if (live) setStatus(s); }, () => { /* the next poll tries again */ }); };
    ask();
    const id = window.setInterval(ask, pollMs);
    return () => { live = false; window.clearInterval(id); };
  }, [round, timing, pollMs]);

  async function again() {
    setBusy(true);
    try {
      await managerFetch('/api/machine-check', { method: 'POST' });
      setStatus((s) => (s ? { ...s, running: true } : s));
      setRound((r) => r + 1);
    } catch { /* still where it was */ }
    setBusy(false);
  }

  async function laptop(answer: boolean) {
    try { setStatus(await managerFetch<CheckStatus>('/api/laptop', { method: 'POST', body: JSON.stringify({ laptop: answer }) })); } catch { /* the buttons stay */ }
  }

  async function next() {
    setBusy(true);
    try {
      const r = await managerFetch<{ link?: string; already?: boolean }>('/api/setup-link', { method: 'POST' });
      if (r.already) { setLink({ kind: 'already' }); onNext?.(null); }
      else if (r.link) {
        window.open(r.link, '_blank', 'noopener');
        setLink({ kind: 'opened', href: r.link });
        onNext?.(r.link);
      } else setLink({ kind: 'bad' });
    } catch (e) {
      setLink(e instanceof ManagerError && e.status === 502 ? { kind: 'bad' } : { kind: 'none' });
    }
    setBusy(false);
  }

  return (
    <SetupFrame scene={<SetupScene light="lit" />} caption={stepCaption(2)} heading={C.THIS_COMPUTER} headingId="manager-heading">
      {timing
        ? <p className="manager-line"><span className="manager-dots" aria-hidden="true"><i /><i /><i /></span>{C.TIMING}</p>
        : <MachineCheck data={status.data!} scene={false} />}
      {!timing && status.ask_laptop && (
        <div role="group" aria-labelledby="manager-laptop" className="manager-ask">
          <p id="manager-laptop">{C.IS_LAPTOP}</p>
          <Button variant="quiet" onClick={() => void laptop(true)}>{C.YES}</Button>
          <Button variant="quiet" onClick={() => void laptop(false)}>{C.NO}</Button>
        </div>
      )}
      {link.kind === 'opened' && (
        <p>{C.OPENED} <a href={link.href} target="_blank" rel="noopener noreferrer">{C.OPEN_BY_HAND}</a></p>
      )}
      {link.kind === 'already' && (
        <p>{C.ALREADY} <a href={C.STEWARD_URL} target="_blank" rel="noopener noreferrer">{C.OPEN_STEWARD}</a></p>
      )}
      {link.kind === 'bad' && <p role="alert" className="manager-error">{C.BAD_ANSWER}</p>}
      <div className="manager-actions">
        <Button busy={busy} onClick={() => void next()}>{C.CONTINUE}</Button>
        <Button variant="quiet" busy={busy || timing} onClick={() => void again()}>{C.CHECK_AGAIN}</Button>
        {canRestore && onRestore && <Button variant="quiet" onClick={onRestore}>{C.RESTORE_FROM_BACKUP}</Button>}
      </div>
    </SetupFrame>
  );
}

import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { CANCEL } from '../../lib/copy';
import { fill } from '../../lib/lines';
import { useRemoval } from '../../lib/useRemoval';
import { Button } from '../../ui/Button';
import { ConfirmSheet } from '../../ui/ConfirmSheet';
import { Field } from '../../ui/Field';
import { useSayShown } from '../../ui/Live';
import { RemovalLine } from '../../ui/RemovalLine';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { useChange } from '../busy';
import { isHeldBack, ManagerError, managerFetch, type BackupFolder, type BackupRun, type BackupsView, type KeptSet, type RestoreProgress } from '../api';
import * as C from '../copy';
import { restoreLabel, when } from '../restoreLabel';

const POLL_MS = 1000;
// A kept set's `restored` when `steward keep` made it (services/restore.py KEEP_NOTE): an update's copy of an install with
// no account, which the update removes once done. One that stays is listed as what it is, never as a restore's, and is
// only ever removed: put back, it would lay an empty install over the books.
const KEEP_COPY = 'copy';
const isCopy = (k: KeptSet) => k.restored === KEEP_COPY;

const FOLDER_MESSAGES: Record<string, string> = { ...C.FOLDER_ERRORS, adopted: C.ADOPTED_FOLDER };
const hasOneDrive = (path: string) => path.split(/[\\/]/).includes('OneDrive');

/** What a restore that failed says: Steward's refusal in its own words, else that it didn't finish. */
function failure(p: RestoreProgress): string {
  if (p.error === 'refused') return (p.refused && C.RESTORE_REFUSED[p.refused]) || C.RESTORE_FAILED;
  if (p.error === 'cant_finish') return C.RESTORE_CANT_FINISH;
  return p.error === 'no_answer' ? C.RESTORE_NO_ANSWER : C.RESTORE_FAILED;
}

const removeLabel = (k: KeptSet, w: string) => (isCopy(k) ? C.removeCopy(w) : `Remove your books from ${w}`);

type Ask = { kind: 'stamp' | 'kept'; id: string; label: string; when: string };
type Outcome = { kind: 'done'; when: string; kept: string | null } | { kind: 'failed'; text: string };

// Where backups go, and putting books back from them. A restore stops Steward for a minute, keeps the books as they were,
// and leaves a line with Undo; kept sets can be put back or removed for good, after a confirm that says so.
export function Backups({ pollMs = POLL_MS, now, onBack }: { pollMs?: number; now?: Date; onBack: () => void }) {
  const [folder, setFolder] = useState<BackupFolder | null>(null);
  const [view, setView] = useState<BackupsView | null>(null);
  const [editing, setEditing] = useState(false);
  const [path, setPath] = useState('');
  const [folderError, setFolderError] = useState<string | null>(null);
  const [changed, setChanged] = useState(false);
  const [busy, setBusy] = useState(false);
  const { change, busyLine } = useChange();
  const [others, setOthers] = useState(false);
  const [asking, setAsking] = useState<Ask | null>(null);
  const [removing, setRemoving] = useState<KeptSet | null>(null);
  const [following, setFollowing] = useState(false);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const remembered = useRef<string | null>(null);       // what the running restore puts back, for the line after it
  const status = useRef<HTMLDivElement>(null);
  const removal = useRemoval();
  const at = now ?? new Date();
  const toStatus = () => status.current;
  // The restore line (running, done with Undo, or why it failed) is said through the page's polite region as it changes.
  useSayShown(status);

  const reload = useCallback(() => {
    managerFetch<BackupsView>('/api/backups').then((v) => { if (v && Array.isArray(v.runs)) setView(v); }, () => { /* the screen keeps what it had */ });
  }, []);

  // Once: where copies go, the copies, and a restore the window finds already running.
  useEffect(() => {
    let live = true;
    managerFetch<BackupFolder>('/api/backups/folder').then((f) => { if (live) setFolder(f); }, () => { /* no folder line */ });
    reload();
    managerFetch<RestoreProgress>('/api/restore/progress').then((p) => { if (live && p.running) setFollowing(true); }, () => { /* none */ });
    return () => { live = false; };
  }, [reload]);

  // While a restore runs, until it is done or failed.
  useEffect(() => {
    if (!following) return;
    let live = true;
    const ask = () => {
      managerFetch<RestoreProgress>('/api/restore/progress').then((p) => {
        if (!live || p.running || (p.state !== 'done' && p.state !== 'failed')) return;
        live = false;           // a poll already on its way back is dropped
        setFollowing(false);
        setOutcome(p.state === 'done'
          ? (remembered.current ? { kind: 'done', when: remembered.current, kept: p.kept } : null)
          : { kind: 'failed', text: failure(p) });
        reload();
      }, () => { /* the next poll tries again */ });
    };
    ask();
    const id = window.setInterval(ask, pollMs);
    return () => { live = false; window.clearInterval(id); };
  }, [following, pollMs, reload]);

  async function restore(a: Ask) {
    setBusy(true);
    try {
      await change('/api/restore', { method: 'POST', body: JSON.stringify({ [a.kind]: a.id }) });
      remembered.current = a.when;
      setOutcome(null);
      setAsking(null);
      setFollowing(true);
    } catch (e) {
      setAsking(null);
      if (!isHeldBack(e)) setOutcome({ kind: 'failed', text: C.RESTORE_FAILED });
    }
    setBusy(false);
  }

  // Undo puts back the books the restore kept: the ones from just before it.
  const undo = (id: string) => restore({ kind: 'kept', id, label: C.UNDO, when: C.JUST_BEFORE });

  async function removeKept(k: KeptSet) {
    setBusy(true);
    try {
      await managerFetch(`/api/kept/${k.id}`, { method: 'DELETE' });
      const made = { when: when(new Date(k.made_at), at) };
      if (isCopy(k)) removal.removed(fill(C.REMOVED_COPY, made));
      else removal.removed(fill(C.REMOVED_KEPT, made));
      setRemoving(null);
      reload();
    } catch { setRemoving(null); setOutcome({ kind: 'failed', text: C.RESTORE_FAILED }); }
    setBusy(false);
  }

  async function useFolder(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setFolderError(null);
    try {
      const r = await change<{ folder: string }>('/api/backups/folder', { method: 'PUT', body: JSON.stringify({ path }) });
      setFolder((f) => f && { ...f, folder: r.folder });
      setEditing(false);
      setChanged(true);
    } catch (err) {
      // A busy or unfinished answer is said by useChange's line, as on every other screen; the field says the rest.
      setFolderError(isHeldBack(err) ? null
        : (err instanceof ManagerError && err.code && FOLDER_MESSAGES[err.code]) || C.FOLDER_FALLBACK);
    }
    setBusy(false);
  }

  const startEdit = () => { setPath(folder?.suggested ?? folder?.folder ?? ''); setFolderError(null); setEditing(true); };
  const ask = (run: BackupRun): Ask => {
    const made = new Date(run.made_at);
    return { kind: 'stamp', id: run.stamp, label: restoreLabel(made, at), when: when(made, at) };
  };
  const [newest, ...rest] = view?.runs ?? [];
  const canRestore = view?.can_restore ?? false;
  const running = following;
  const shown = folder?.folder ?? null;

  return (
    <SetupFrame scene={<SetupScene light="lit" />} caption={C.HERE} heading={C.BACKUPS} headingId="manager-heading">
      {folder && (
        <>
          <p>{shown ? C.folderLine(shown) : C.INSIDE}</p>
          <p className="manager-muted">{C.ENCRYPTED}{shown && hasOneDrive(shown) && ` ${C.ONEDRIVE_OK}`}</p>
          {shown && !C.SYNCED.test(shown) && <p className="manager-muted">{C.SAME_COMPUTER}</p>}
          {folder.adopted && (
            <p className="manager-muted">{C.ADOPTED_FOLDER} <a href={C.ADOPTED_FOLDER_HREF} target="_blank" rel="noopener noreferrer">{C.ADOPTED_FOLDER_LINK}</a></p>
          )}
          {changed && <p>{C.OLD_STAY}</p>}
          {!folder.adopted && !editing && <div className="manager-actions"><Button variant="quiet" onClick={startEdit}>{C.CHANGE}</Button></div>}
          {editing && (
            <form className="manager-form" onSubmit={(e) => void useFolder(e)}>
              <Field label={C.FOLDER} error={folderError}>
                <input value={path} autoComplete="off" spellCheck={false} onChange={(e) => setPath(e.target.value)} />
              </Field>
              <p className="manager-muted">{C.RESTARTS}</p>
              <div className="manager-actions">
                <Button type="submit" busy={busy}>{C.USE_FOLDER}</Button>
                <Button variant="quiet" onClick={() => setEditing(false)}>{CANCEL}</Button>
              </div>
            </form>
          )}
        </>
      )}

      <div ref={status} tabIndex={-1} className="manager-status">
        {running && <p className="manager-line"><span className="manager-dots" aria-hidden="true"><i /><i /><i /></span>{C.RESTORING}</p>}
        {outcome?.kind === 'done' && (
          <p>{C.restored(outcome.when)}{' '}
            {outcome.kept && <Button variant="quiet" busy={busy} onClick={() => void undo(outcome.kept!)}>{C.UNDO}</Button>}
          </p>
        )}
        {busyLine}
        {outcome?.kind === 'failed' && <p role="alert" className="manager-error">{outcome.text}</p>}
      </div>

      {view && canRestore && !running && (
        newest ? (
          <div className="manager-actions">
            <Button onClick={() => setAsking(ask(newest))}>{restoreLabel(new Date(newest.made_at), at)}</Button>
            {rest.length > 0 && <Button variant="quiet" onClick={() => setOthers((o) => !o)}>{C.CHOOSE_ANOTHER}</Button>}
          </div>
        ) : <p className="manager-muted">{C.RESTORE_REFUSED.no_copy}</p>
      )}
      {others && !running && rest.length > 0 && (
        <ul className="manager-copies">
          {rest.map((r) => {
            const a = ask(r);
            return <li key={r.stamp}><Button variant="quiet" onClick={() => setAsking(a)}>{a.label}</Button></li>;
          })}
        </ul>
      )}

      {view && ([[C.KEPT, view.kept.filter((k) => !isCopy(k)), 'manager-kept'],
        [C.KEPT_UPDATE, view.kept.filter(isCopy), 'manager-kept-update']] as const).map(([heading, sets, id]) => sets.length > 0 && (
        <section key={id} aria-labelledby={id}>
          <h2 id={id} className="manager-sub">{heading}</h2>
          <ul className="manager-copies">
            {sets.map((k) => {
              const w = when(new Date(k.made_at), at);
              return (
                <li key={k.id}>
                  <span>{isCopy(k) ? C.copyLine(w) : C.keptLine(w)}</span>
                  <span className="manager-actions">
                    {!isCopy(k) && canRestore && !running && <Button variant="quiet" onClick={() => void restore({ kind: 'kept', id: k.id, label: C.PUT_BACK, when: w })}>{C.PUT_BACK}</Button>}
                    <Button variant="quiet" aria-label={removeLabel(k, w)} onClick={() => setRemoving(k)}>{C.REMOVE}</Button>
                  </span>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
      <RemovalLine removal={removal} holdsFocus />

      <div className="manager-actions"><Button variant="quiet" onClick={onBack}>{C.BACK_TO_STEWARD}</Button></div>

      <ConfirmSheet open={asking !== null} title={asking ? `${asking.label}?` : ''} body={asking ? C.confirmRestore(asking.when) : undefined}
        action={C.RESTORE} variant="primary" busy={busy} onConfirm={() => asking && void restore(asking)} onClose={() => setAsking(null)}
        returnTo={toStatus} />
      <ConfirmSheet open={removing !== null} title={removing ? `${removeLabel(removing, when(new Date(removing.made_at), at))}?` : ''}
        body={removing && isCopy(removing) ? C.REMOVE_COPY_CONFIRM : C.REMOVE_CONFIRM}
        action={C.REMOVE} busy={busy} onConfirm={() => removing && void removeKept(removing)} onClose={() => setRemoving(null)}
        returnTo={removal.returnTo} />
    </SetupFrame>
  );
}

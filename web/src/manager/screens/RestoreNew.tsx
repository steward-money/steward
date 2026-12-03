import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { Button } from '../../ui/Button';
import { Field } from '../../ui/Field';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { useChange } from '../busy';
import { isHeldBack, ManagerError, managerFetch, type RestoreDown, type RestoreFinish, type RestoreFromView, type RestoreNewStatus } from '../api';
import * as C from '../copy';
import { when } from '../restoreLabel';

const POLL_MS = 2000;
const STOPPED_POLLS = 3;          // polls in a row that find Steward not running, while a restore waits
const FOLDER_MESSAGES: Record<string, string> = { ...C.FOLDER_ERRORS, unreadable: C.CANT_READ };

// Restore on a new computer. This window points Steward at a folder of backups (read-only) and opens Steward's own first
// run, where the spare key is typed; it holds, sends and shows no key. The lines it has said stay while the screen is
// open, and follow Steward's own account of the restore (`steward restore-new-status`) until it is done or failed.
// A restore Steward's own start left half done keeps Steward down, so nothing of it answers: the window then asks a
// runner of Steward's image where the restore stands, once each time it finds Steward down, and offers Finish the
// restore, which the manager runs with Steward's own `restore --resume`. A Steward that Docker keeps starting again
// gets no runner: the manager says it keeps stopping, and Finish the restore stops it and looks then.
export function RestoreNew({ onClose, pollMs = POLL_MS }: { onClose: () => void; pollMs?: number }) {
  const [view, setView] = useState<RestoreFromView | null>(null);
  const [path, setPath] = useState('');
  const [folderError, setFolderError] = useState<string | null>(null);
  const [opened, setOpened] = useState<string | null>(null);        // the link, once the key page was opened
  const [stopped, setStopped] = useState(false);                     // Steward isn't running while a restore waits
  const [released, setReleased] = useState(false);                   // Stop reading it was pressed
  const [busy, setBusy] = useState(false);
  const [refusal, setRefusal] = useState<{ code: string | null } | null>(null);   // Steward refused the finish
  const [finishFailed, setFinishFailed] = useState(false);
  const [, said] = useState(0);                                      // a runner's answer came: show it
  const { change, busyLine } = useChange();
  const last = useRef<RestoreNewStatus | null>(null);               // Steward's last answer: kept while it can't answer
  const down = useRef(0);
  const filled = useRef(false);
  const looked = useRef(false);                                      // the first look at Steward has been taken
  const askedDown = useRef(false);                                   // a runner was asked, since Steward was last up
  const heard = useRef(false);                                       // Steward itself has said what it can read
  const noRestore = useRef(false);                                   // a finish found no restore behind the starting over

  // Steward is down, so a runner of its image says where the restore stands. Asked once each time Steward is found
  // down: when the screen opens on it, or after it stayed down through a restore's polls.
  const lookDown = useCallback(() => managerFetch<RestoreDown>('/api/restore-from/down').then((d) => {
    if (!d || !d.status) return;
    if (d.status.refused === C.RESTORE_NEW_LOOPING && noRestore.current) return;
    // A runner isn't pointed at the folder of backups, so what it counts there says nothing: Steward's own count stays.
    last.current = { ...d.status, folder: last.current?.folder ?? false, runs: last.current?.runs ?? 0, newest: last.current?.newest ?? null };
    if (d.status.state !== 'waiting') { down.current = 0; setStopped(false); }
    said((n) => n + 1);
  }, () => { /* the screen keeps what it had */ }), []);

  const take = useCallback((v: RestoreFromView) => {
    if (v.status) { last.current = v.status; heard.current = true; }
    if (last.current?.state === 'waiting' && !v.running) down.current += 1; else down.current = 0;
    setStopped(down.current >= STOPPED_POLLS);
    if (v.running) askedDown.current = false;
    else if (!askedDown.current && (!looked.current || down.current >= STOPPED_POLLS)) { askedDown.current = true; void lookDown(); }
    looked.current = true;
    if (!filled.current && v.folder === null) { filled.current = true; setPath(v.suggested ?? ''); }
    setView(v);
  }, [lookDown]);
  const look = useCallback(() => managerFetch<RestoreFromView>('/api/restore-from').then(take, () => { /* the next look tries again */ }), [take]);

  useEffect(() => { void look(); }, [look]);

  const state = last.current?.state ?? 'none';
  // A start that kept the pending restore: its books may be partly moved, so this Steward isn't empty, and a key
  // entered again would start over them.
  const looping = state === 'failed' && last.current?.refused === C.RESTORE_NEW_LOOPING;
  const halted = state === 'failed' && (looping || C.RESTORE_NEW_HALTED.has(last.current?.refused ?? ''));
  const polling = view !== null && state !== 'done' && ((view.folder !== null && opened !== null) || state === 'waiting' || halted);
  useEffect(() => {
    if (!polling) return;
    const id = window.setInterval(() => { void look(); }, pollMs);
    return () => window.clearInterval(id);
  }, [polling, pollMs, look]);

  async function useFolder(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setFolderError(null);
    try {
      await change('/api/restore-from', { method: 'PUT', body: JSON.stringify({ path }) });
      setReleased(false);
      await look();
    } catch (err) {
      setFolderError(isHeldBack(err) ? null : (err instanceof ManagerError && err.code && FOLDER_MESSAGES[err.code]) || C.FOLDER_FALLBACK);
    }
    setBusy(false);
  }

  async function enterKey() {
    setBusy(true);
    try {
      const r = await change<{ link?: string }>('/api/restore-from/link', { method: 'POST' });
      if (r.link) {
        window.open(r.link, '_blank', 'noopener');
        setOpened(r.link);
      }
    } catch { await look(); /* a busy line, or the screen as it is now (an account made meanwhile: no key button) */ }
    setBusy(false);
  }

  async function startSteward() {
    setBusy(true);
    try { await change('/api/start', { method: 'POST' }); down.current = 0; setStopped(false); } catch { /* stays */ }
    setBusy(false);
  }

  // Finish the restore Steward's start left half done. Finished: Steward is starting, and the lines follow it as they
  // follow any restore. Refused: Steward stays stopped, with the line for someone who can help.
  async function finishRestore() {
    setBusy(true);
    setRefusal(null);
    setFinishFailed(false);
    try {
      const r = await change<RestoreFinish>('/api/restore-from/finish', { method: 'POST' });
      if (r.outcome === 'finished') {
        if (last.current) last.current = { ...last.current, state: 'waiting', refused: null };
        down.current = 0;
        setStopped(false);
      } else if (r.outcome === 'refused') setRefusal({ code: r.refused });
      if (r.outcome !== 'refused') askedDown.current = false;       // Steward down after this is asked about again
      if (r.outcome === 'nothing') {                                // and at once: what the screen showed was stale
        looked.current = false;
        if (last.current?.refused === C.RESTORE_NEW_LOOPING) { noRestore.current = true; last.current = null; }
      }
    } catch (err) { if (!isHeldBack(err)) setFinishFailed(true); }
    await look();
    setBusy(false);
  }

  async function stopReading() {
    setBusy(true);
    try { await change('/api/restore-from', { method: 'PUT', body: JSON.stringify({ path: null }) }); setReleased(true); } catch { /* stays */ }
    await look();
    setBusy(false);
  }

  async function newAccount() {
    if (view?.folder && state !== 'done') {
      setBusy(true);
      try { await change('/api/restore-from', { method: 'PUT', body: JSON.stringify({ path: null }) }); } catch { setBusy(false); return; }
      setBusy(false);
    }
    onClose();
  }

  const folder = view?.folder ?? null;
  const done = state === 'done';
  const shown = done || folder !== null;           // the folder lines: a restore that finished stays on its own screen
  const runs = last.current?.runs ?? 0;
  const newest = last.current?.newest ?? null;
  const waiting = state === 'waiting';
  const failed = state === 'failed';
  const answered = heard.current;                  // Steward has said what it can read, on this screen
  const notRunning = view !== null && !view.running;
  // Stop reading it, wherever the folder is no longer needed or may be what keeps Steward down: a folder that moved
  // or a drive unplugged makes Docker refuse the bind, and Steward can't start until it is back or unbound. Never
  // while a restore is half done: that is what keeps Steward down, and unbinding would only start it into it again.
  const canStop = folder !== null && !released && !halted
    && (done || view?.why === 'has_account' || (notRunning && (!waiting || stopped)));

  return (
    <SetupFrame scene={<SetupScene light="lit" />} heading={C.RESTORE_HEADING} headingId="manager-heading">
      <p>{C.RESTORE_LEDE}</p>

      {!shown && view && !halted && (
        <form className="manager-form" onSubmit={(e) => void useFolder(e)}>
          <Field label={C.BACKUP_FOLDER} error={folderError}>
            <input value={path} autoComplete="off" spellCheck={false} onChange={(e) => setPath(e.target.value)} />
          </Field>
          <div className="manager-actions"><Button type="submit" busy={busy}>{C.USE_FOLDER}</Button></div>
        </form>
      )}

      {folder !== null && !released && answered && (
        <>
          <p>{C.canRead(folder)}</p>
          <p>{runs > 0 && newest ? C.foundRuns(runs, when(new Date(newest), new Date())) : C.NO_RUNS}</p>
        </>
      )}

      {folder !== null && view?.can && runs > 0 && !waiting && !done && !halted && (
        <>
          <div className="manager-actions"><Button busy={busy} onClick={() => void enterKey()}>{C.ENTER_KEY}</Button></div>
          <p className="manager-muted">{C.KEY_GOES_TO_STEWARD}</p>
        </>
      )}
      {opened && <p>{C.OPENED} <a href={opened} target="_blank" rel="noopener noreferrer">{C.OPEN_BY_HAND}</a></p>}

      {waiting && (
        <p className="manager-line"><span className="manager-dots" aria-hidden="true"><i /><i /><i /></span>{C.RESTORING_BOOKS}</p>
      )}
      {waiting && stopped && (
        <>
          <p>{C.STOPPED_TO_RESTORE}</p>
          <div className="manager-actions"><Button busy={busy} onClick={() => void startSteward()}>{C.START_STEWARD}</Button></div>
        </>
      )}

      {failed && (
        <>
          <p role="alert" className="manager-error">{looping ? C.KEEPS_STOPPING : (last.current?.refused && C.RESTORE_NEW_WORDS[last.current.refused]) || C.RESTORE_NEW_WORDS.interrupted}</p>
          {!halted && <p>{C.STILL_EMPTY}</p>}
        </>
      )}
      {halted && (
        <>
          {refusal && (
            <>
              <p role="alert" className="manager-error">{C.FINISH_REFUSED}</p>
              <p><code>{C.finishHelp(refusal.code)}</code></p>
            </>
          )}
          {finishFailed && <p role="alert" className="manager-error">{C.FINISH_FAILED}</p>}
          <div className="manager-actions"><Button busy={busy} onClick={() => void finishRestore()}>{C.FINISH_RESTORE}</Button></div>
        </>
      )}

      {done && (
        <>
          <p>{C.BOOKS_BACK}</p>
          <p>{C.EMPTY_REPLACED}</p>
          <p>{C.AFTER_RESTORE}</p>
          <p><a href={C.STEWARD_URL} target="_blank" rel="noopener noreferrer">{C.OPEN_STEWARD}</a></p>
        </>
      )}

      {folder !== null && canStop && (
        <div>
          {notRunning && !waiting ? <p>{C.notRunningReads(folder)}</p> : done && <p>{C.stillReads(folder)}</p>}
          <div className="manager-actions">
            <Button variant="quiet" busy={busy} onClick={() => void stopReading()}>{C.STOP_READING}</Button>
          </div>
          <p className="manager-muted">{C.RESTARTS_ONCE}</p>
        </div>
      )}

      {busyLine}
      <div className="manager-actions">
        {done || halted
          ? <Button variant="quiet" onClick={onClose}>{C.BACK_TO_STEWARD}</Button>
          : <Button variant="quiet" busy={busy} onClick={() => void newAccount()}>{C.NEW_ACCOUNT_INSTEAD}</Button>}
      </div>
    </SetupFrame>
  );
}

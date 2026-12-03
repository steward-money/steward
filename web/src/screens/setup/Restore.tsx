import { SetupWindowHelp } from '../../ui/SetupWindowHelp';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { api, ApiError, json } from '../../api/client';
import { dateLabelFromIso } from '../../lib/format';
import { Button } from '../../ui/Button';
import { Field } from '../../ui/Field';
import { Shown } from '../../ui/Live';
import { Notice } from '../../ui/Notice';
import * as C from './copy';

type Run = { stamp: string; made_at: string; files: number };
type Look = { folder: string | null; runs: Run[] };
type Phase = 'form' | 'waiting' | 'done' | 'halted' | 'down';
type Status = { state: 'none' | 'waiting' | 'done' | 'failed'; refused: string | null; without?: number | null };

const MAX_KEY_FILE = 8 * 1024;
// A refusal of this backup, where another one may still open with the same key.
const TRY_EARLIER = new Set(['wrong_key', 'incomplete', 'damaged', 'newer']);
// "none" answers in a row after the key was taken: Steward has nothing waiting (another tab's arm replaced it, say).
export const NONE_LIMIT = 5;
// A start that kept the pending restore: its books may be partly moved, so neither the form nor "still empty" is true.
const HALTED = new Set(['stuck', 'unfinished']);
// Asks in a row that Steward didn't answer, after the key was taken: three minutes of them, 2 seconds apart. A
// restore takes Steward down for well under that. Past it, Steward is down and stays down (a restore that stopped
// partway stops it at every start), so the page stops asking and says what the setup window says.
export const DOWN_LIMIT = 90;

/** Restore from a backup, in Steward's first run (simple install 3c). The spare key lives in this component's state
 *  only: it is sent in the body of one POST, cleared when that request returns, on Back and on unmount, and is never
 *  written to storage, the address or history. */
export function Restore({ token, managed, onBack, pollMs = 2000, downLimit = DOWN_LIMIT }: { token: string; managed: boolean; onBack: () => void; pollMs?: number; downLimit?: number }) {
  const [look, setLook] = useState<Look | null>(null);
  const [lookError, setLookError] = useState('');
  const [key, setKey] = useState('');
  const [stamp, setStamp] = useState('');
  const [phase, setPhase] = useState<Phase>('form');
  const [refusal, setRefusal] = useState<{ code: string; text: string } | null>(null);
  const [failedWhy, setFailedWhy] = useState('');
  const [fileError, setFileError] = useState('');
  const [busy, setBusy] = useState(false);
  const [without, setWithout] = useState(0);
  const file = useRef<HTMLInputElement>(null);

  useEffect(() => () => setKey(''), []);

  useEffect(() => {
    let live = true;
    api<Look>('/api/setup/restore/look', json({ token })).then(
      (r) => { if (live) setLook(r); },
      (e: unknown) => { if (live) setLookError(e instanceof ApiError ? e.message : C.COULDNT); },
    );
    return () => { live = false; };
  }, [token]);

  // After the key is taken Steward restarts, so a request that fails is Steward not being back yet. One that keeps
  // failing is Steward down for good: the page stops asking.
  useEffect(() => {
    if (phase !== 'waiting') return;
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let nones = 0;
    let downs = 0;
    const ask = () => {
      api<Status>('/api/setup/restore').then(
        (s) => {
          if (!live) return;
          downs = 0;
          if (s.state === 'done') { setWithout(typeof s.without === 'number' ? s.without : 0); setPhase('done'); return; }
          if (s.state === 'failed' && HALTED.has(s.refused ?? '')) { setFailedWhy(C.WORDS[s.refused!]!); setPhase('halted'); return; }
          if (s.state === 'failed') { setFailedWhy(C.WORDS[s.refused ?? ''] ?? C.COULDNT); setPhase('form'); return; }
          nones = s.state === 'none' ? nones + 1 : 0;
          if (nones >= NONE_LIMIT) { setFailedWhy(C.LOST); setPhase('form'); return; }
          timer = setTimeout(ask, pollMs);
        },
        () => {
          if (!live) return;
          downs += 1;
          if (downs >= downLimit) { setPhase('down'); return; }
          timer = setTimeout(ask, pollMs);
        },
      );
    };
    ask();
    return () => { live = false; clearTimeout(timer); };
  }, [phase, pollMs, downLimit]);

  function back() {
    setKey('');
    onBack();
  }

  async function loadFile(f: File | undefined) {
    if (!f) return;
    setFileError('');
    if (f.size > MAX_KEY_FILE || !f.type.startsWith('text/')) { setFileError(C.NOT_A_KEY_FILE); return; }
    try { setKey(await f.text()); } catch { setFileError(C.NOT_A_KEY_FILE); }
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setRefusal(null);
    setFailedWhy('');
    setFileError('');
    try {
      await api('/api/setup/restore', json(stamp ? { token, key, stamp } : { token, key }));
      setPhase('waiting');
    } catch (err) {
      const code = err instanceof ApiError ? (err.body as { code?: unknown } | null)?.code : undefined;
      setRefusal({ code: typeof code === 'string' ? code : '', text: err instanceof ApiError ? err.message : C.COULDNT });
    } finally {
      setKey('');
      setBusy(false);
    }
  }

  if (lookError) return <><Notice tone="error">{lookError}</Notice><Button variant="quiet" className="btn--block" onClick={back}>{C.BACK}</Button></>;
  if (!look) return <div aria-busy="true" />;
  if (!look.folder || look.runs.length === 0) {
    return (
      <>
        <p>{managed ? C.NO_FOLDER_MANAGED : C.NO_FOLDER_HAND}</p>
        {managed && <SetupWindowHelp />}
        {!managed && <p><a className="link" href={C.BACKUPS_GUIDE} target="_blank" rel="noreferrer">{C.BACKUPS_GUIDE_LINK}</a></p>}
        <Button variant="quiet" className="btn--block" onClick={back}>{C.BACK}</Button>
      </>
    );
  }
  if (phase === 'halted') return <Notice tone="error">{failedWhy}</Notice>;
  if (phase === 'down') {
    return (
      <>
        <Notice tone="error"><p>{C.STOPPED_TO_RESTORE}</p><p>{managed ? C.STOPPED_MANAGED : C.STOPPED_HAND}</p>{managed && <SetupWindowHelp />}</Notice>
        <Button variant="quiet" className="btn--block" onClick={() => setPhase('waiting')}>{C.CHECK_AGAIN}</Button>
      </>
    );
  }
  if (phase === 'done') {
    return (
      <>
        <h3>{C.DONE_HEADING}</h3>
        <p>{C.DONE}</p>
        <p>{C.EMPTY_REPLACED}</p>
        {without > 0 && <p>{C.without(without)}</p>}
        <Link className="btn btn--primary btn--block" to="/login">{C.SIGN_IN}</Link>
      </>
    );
  }
  const chosen = look.runs.find((r) => r.stamp === stamp) ?? look.runs[0];
  const today = new Date();
  const when = (r: Run) => dateLabelFromIso(r.made_at, today);
  const waiting = phase === 'waiting';
  const offerEarlier = refusal !== null && TRY_EARLIER.has(refusal.code) && look.runs.length > 1;
  return (
    <form onSubmit={submit}>
      <p>{C.NEWEST.replace('{date}', when(chosen)).replace('{folder}', look.folder)}</p>
      {offerEarlier && (
        <Field label={C.EARLIER}>
          <select value={stamp || look.runs[0].stamp} disabled={waiting} onChange={(e) => setStamp(e.target.value === look.runs[0].stamp ? '' : e.target.value)}>
            {look.runs.map((r) => <option key={r.stamp} value={r.stamp}>{when(r)}</option>)}
          </select>
        </Field>
      )}
      <Field label={C.SPARE_KEY} hint={C.SPARE_KEY_HINT} error={fileError || undefined}>
        <textarea rows={3} autoComplete="off" spellCheck={false} autoCapitalize="none" value={key} disabled={waiting}
          onChange={(e) => setKey(e.target.value)} />
      </Field>
      <input ref={file} type="file" hidden tabIndex={-1} accept=".txt,text/plain" aria-label={C.LOAD_FILE}
        onChange={(e) => { void loadFile(e.target.files?.[0]); e.target.value = ''; }} />
      <Button variant="quiet" className="btn--block" disabled={waiting} onClick={() => file.current?.click()}>{C.LOAD_FILE}</Button>
      {refusal && <Notice tone="error">{refusal.text}</Notice>}
      {failedWhy && <Notice tone="error"><p>{failedWhy}</p><p>{C.STILL_EMPTY}</p></Notice>}
      {waiting && <Shown as="div"><p>{C.KEY_OK}</p><p>{C.RESTORING}</p></Shown>}
      <Button type="submit" className="btn--block" busy={busy} disabled={waiting}>{C.RESTORE}</Button>
      <Button variant="quiet" className="btn--block" disabled={waiting} onClick={back}>{C.BACK}</Button>
    </form>
  );
}

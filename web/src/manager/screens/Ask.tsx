import { useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from 'react';
import { composing } from '../../lib/ime';
import { useRemoval } from '../../lib/useRemoval';
import { Button } from '../../ui/Button';
import { ConfirmSheet } from '../../ui/ConfirmSheet';
import { Field } from '../../ui/Field';
import { RemovalLine } from '../../ui/RemovalLine';
import { DrawnCheck } from '../../ui/scene/DrawnCheck';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { useChange } from '../busy';
import { ManagerError, managerFetch, type AskPhase, type AskProgress } from '../api';
import * as C from '../copy';

const POLL_MS = 1000;
const SLOW_POLL_MS = 3000;
const FAST: readonly AskPhase[] = ['downloading', 'checking', 'starting', 'turning_off'];
const SLOW: readonly AskPhase[] = ['name_check', 'pair'];
// The phases of turning Ask on, in the order they are reached; each line stays once its phase is behind.
const ORDER: readonly AskPhase[] = ['downloading', 'checking', 'starting', 'name_check', 'key', 'pair', 'on'];

type Line = { id: string; text: ReactNode; done: boolean };
// The key's line once Ask is past the key step, by what the manager holds against it; any other note is the plain one.
const KEY_LINE: Record<string, ReactNode> = {
  unchecked: C.KEY_UNCHECKED, cap_spent: C.KEY_CAP_SPENT, config: C.KEY_CONFIG,
  billing: <Linked line={C.KEY_BILLING} word="Add some" href={C.ANTHROPIC_BILLING} />,
};

/** A code letter by letter for a screen reader: `K7M-4QX` as `K 7 M, 4 Q X`. */
const spoken = (code: string) => code.split('-').map((group) => group.split('').join(' ')).join(', ');

/** Whether this browser masks a text field with -webkit-text-security (Chrome, Edge and Safari do). */
const canMask = () => typeof CSS !== 'undefined' && typeof CSS.supports === 'function' && CSS.supports('-webkit-text-security', 'disc');

/** The key's field. The key lives in this component alone: it is trimmed and posted, cleared whatever the answer, and
 *  cleared again when the field leaves the page. It is never put in browser storage, in a query cache or in any text
 *  outside the field. It is a text field masked by CSS, never type=password, which is what a browser offers to save
 *  whatever autocomplete says; it sits in a form (so a Field's error is focused on submit) that never navigates. Show the key unmasks it. Where the browser can't mask it, the field
 *  stays plainly visible and says so, with no Show the key. Autocorrect, spellcheck, autocomplete and password managers
 *  are told to leave it alone where they listen. Submitting the form, by Enter or the button, saves; an Enter that is composing text does not. `onSave` answers with the words for what went
 *  wrong, or null; `note` is what the manager holds against the key the gateway has, shown until a save says otherwise. */
function KeyField({ onSave, note = null }: { onSave: (key: string) => Promise<string | null>; note?: string | null }) {
  const [key, setKey] = useState('');
  const [masks] = useState(canMask);
  const [shown, setShown] = useState(false);
  const showsId = useId();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  useLayoutEffect(() => {
    const field = input.current;
    return () => { if (field) field.value = ''; };
  }, []);

  async function save(e: FormEvent) {
    e.preventDefault();
    const sent = key.trim();
    if (!sent || busy) return;
    setBusy(true);
    setError(null);
    try { setError(await onSave(sent)); }
    finally { setKey(''); setBusy(false); }
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === 'Enter' && composing(e)) e.preventDefault();      // choosing a character is not saving
  }

  return (
    <form className="manager-form" autoComplete="off" noValidate onSubmit={(e) => void save(e)}>
      <Field label={C.KEY_LABEL} hint={C.KEY_HELP} error={error ?? note} describedBy={masks ? undefined : showsId}>
        <input ref={input} type="text" className={masks && !shown ? 'manager-masked' : undefined} autoComplete="off" spellCheck={false}
          autoCapitalize="off" autoCorrect="off" data-form-type="other" data-1p-ignore data-lpignore="true" data-bwignore value={key} onChange={(e) => setKey(e.target.value)} onKeyDown={onKeyDown} />
      </Field>
      {masks
        ? <label className="manager-show"><input type="checkbox" checked={shown} onChange={(e) => setShown(e.target.checked)} />{C.SHOW_KEY}</label>
        : <p id={showsId} className="manager-muted">{C.KEY_SHOWS}</p>}
      <p className="manager-muted"><Linked line={C.KEY_NEW} word="add credits" href={C.ANTHROPIC_BILLING} /></p>
      <p className="manager-muted">{C.KEY_TEST}</p>
      <div className="manager-actions"><Button type="submit" busy={busy}>{C.SAVE_KEY}</Button></div>
    </form>
  );
}

/** "Anthropic" in a line, linked to where keys are made. */
export function Linked({ line, word, href }: { line: string; word: string; href: string }) {
  const [before = '', after = ''] = line.split(word);
  return <>{before}<a href={href} target="_blank" rel="noopener noreferrer">{word}</a>{after}</>;
}

/** Ask on this computer: what it takes, then the gateway downloaded, checked and started, its name check, the Claude key
 *  typed here and handed straight on, the pairing code to type into Steward, and the way back. The window follows the
 *  manager's /api/ask (every second while it works, every three while it waits for a person). `openOff` opens on the
 *  question about turning it off; `onModel` opens the screen for a local model, when there is one. */
export function Ask({ openOff = false, pollMs = POLL_MS, slowPollMs = SLOW_POLL_MS, onModel, onClose }: {
  openOff?: boolean; pollMs?: number; slowPollMs?: number; onModel?: () => void; onClose: () => void;
}) {
  const [progress, setProgress] = useState<AskProgress | null>(null);
  const [busy, setBusy] = useState(false);
  const { change, busyLine } = useChange();
  const [asking, setAsking] = useState(openOff);
  const [askingKey, setAskingKey] = useState(false);
  const [keyFailed, setKeyFailed] = useState(false);
  const [turnedOff, setTurnedOff] = useState(false);
  const removal = useRemoval();
  const size = useRef(0);               // the gateway's download size, kept from the run for the line that stays
  const onButton = useRef<HTMLButtonElement>(null);
  const offButton = useRef<HTMLButtonElement>(null);
  const status = useRef<HTMLUListElement>(null);
  const phase = progress?.phase ?? null;
  if (progress && progress.download[1] > 0) size.current = progress.download[1];

  const look = () => { managerFetch<AskProgress>('/api/ask').then(setProgress, () => { /* the next poll tries again */ }); };

  // Every second while it works, every three while it waits for the name check or for a person, and otherwise not at all.
  const ms = phase === null || FAST.includes(phase) ? pollMs : SLOW.includes(phase) ? slowPollMs : null;
  useEffect(() => {
    let live = true;
    const ask = () => { managerFetch<AskProgress>('/api/ask').then((p) => { if (live) setProgress(p); }, () => { /* the next poll tries again */ }); };
    ask();
    if (ms === null) return () => { live = false; };
    const id = window.setInterval(ask, ms);
    return () => { live = false; window.clearInterval(id); };
  }, [ms]);

  /** A POST; with `atAnswer`, the screen moves to the phase the answer says the run is at, so no step is ticked
   *  before the manager has done it. */
  async function send(path: string, atAnswer = false) {
    setBusy(true);
    try {
      const answer = await change<{ phase?: AskPhase }>(path, { method: 'POST' });
      const at = atAnswer ? answer?.phase : undefined;
      if (at) setProgress((p) => (p ? { ...p, error: null, phase: at } : p));
      look();
    } catch { /* still where it was, and the button is there to press again; a busy answer shows its line */ }
    setBusy(false);
  }
  const turnOn = () => { setTurnedOff(false); void send('/api/ask/on', true); };
  const getCode = () => void send('/api/ask/code');
  async function turnOff() {
    setBusy(true);
    try {
      await change('/api/ask/off', { method: 'POST' });
      setTurnedOff(true);
      setProgress((p) => (p ? { ...p, phase: 'turning_off', error: null } : p));
      setAsking(false);
      look();
    } catch { /* still on: the confirm is there to press again */ }
    setBusy(false);
  }
  async function removeKey() {
    setBusy(true);
    setKeyFailed(false);
    try {
      await managerFetch('/api/ask/key', { method: 'DELETE' });
      removal.removed(C.KEY_REMOVED);
      setAskingKey(false);
      look();
    } catch {
      setKeyFailed(true);
      setAskingKey(false);
    }
    setBusy(false);
  }
  /** The key typed here: the words for what went wrong, or null once the gateway has it. */
  async function saveKey(key: string): Promise<string | null> {
    try {
      await managerFetch('/api/ask/key', { method: 'POST', body: JSON.stringify({ key }) });
      look();
      return null;
    } catch (e) {
      look();                      // what the gateway holds now: a refused key it couldn't remove keeps Ask here
      const code = e instanceof ManagerError ? e.code : undefined;
      return C.KEY_ERRORS[code && code in C.KEY_ERRORS ? (code as keyof typeof C.KEY_ERRORS) : 'failed'];
    }
  }

  // Once it is off after being turned off, the button that turns it on again takes focus (the status line held it until then).
  useEffect(() => { if (phase === 'off' && turnedOff) onButton.current?.focus(); }, [phase, turnedOff]);
  useEffect(() => { if (phase === 'turning_off' && turnedOff) status.current?.focus(); }, [phase, turnedOff]);
  const toAction = () => offButton.current ?? status.current ?? onButton.current;

  // The lines that stay: a check once done, and breathing dots while it runs.
  const lines: Line[] = [];
  const at = phase ? ORDER.indexOf(phase) : -1;
  if (progress && phase === 'turning_off') lines.push({ id: 'off', text: C.TURNING_OFF_ASK, done: false });
  if (progress && at >= 0) {
    const [done, total] = progress.download;
    lines.push({ id: 'dl', done: at > 0, text: at === 0 ? C.gwDownloading(done, total) : size.current > 0 ? C.gwDownloaded(C.sizeLabel(size.current)) : C.GW_DOWNLOADED });
    if (at >= 1) lines.push({ id: 'chk', done: at > 1, text: at === 1 ? C.CHECKING : C.CHECKED });
    if (at >= 2) lines.push({ id: 'up', done: at > 2, text: at === 2 ? C.GW_STARTING : C.GW_STARTED });
    if (at >= 3) lines.push({ id: 'names', done: at > 3, text: at === 3 ? C.NAMES_GETTING : C.NAMES_READY });
    if (at >= 5) lines.push({ id: 'key', done: true, text: KEY_LINE[progress.key_note ?? ''] ?? C.KEY_SAVED });
    if (at >= 6) lines.push({ id: 'pair', done: true, text: C.PAIRED });
  }

  // The gateway holds a key Anthropic refused (it couldn't remove it, or it was found so after a restart): Ask stays
  // at the key step, which says so and offers to remove it.
  const heldRefused = progress?.key_note === 'refused_kept' || progress?.key_note === 'refused_held';
  const canOff = phase === 'name_check' || phase === 'key' || phase === 'pair' || phase === 'on';     // once the gateway is up, a person who stops here can turn it off
  // A question about turning it off, asked (or opened on) where Ask can't turn off, is dropped: it never pops up later.
  useEffect(() => { if (phase !== null && !canOff) setAsking(false); }, [phase, canOff]);
  const error = phase === 'off' ? progress?.error ?? null : null;
  const adopted = error === 'not_own';
  const memory = error === 'needs_memory' && progress?.memory_gb != null ? progress : null;      // Docker has too little: what it has, and what to do
  const kept = progress?.kept === true;
  const minutes = progress?.code_seconds == null ? null : Math.max(1, Math.ceil(progress.code_seconds / 60));

  return (
    <SetupFrame scene={<SetupScene light="lit" smoke={phase === 'on'} />} caption={C.HERE} heading={C.ASK} headingId="manager-heading">
      {progress === null && <div aria-busy="true" />}
      {phase === 'off' && adopted && (
        <>
          <p>{C.ASK_ADOPTED}</p>
          <p className="manager-muted"><a href={C.GATEWAY_GUIDE} target="_blank" rel="noopener noreferrer">{C.GATEWAY_GUIDE_LINK}</a></p>
        </>
      )}
      {phase === 'off' && !adopted && (
        <>
          {kept ? <p>{C.ASK_OFF_LINE}</p> : (
            <>
              <p>{C.ASK_LEAD}</p>
              <h2 className="manager-sub">{C.ASK_TAKES}</h2>
              <ul className="manager-takes">
                <li>{C.ASK_COST}</li>
                <li>{C.ASK_DOWNLOADS}</li>
                <li>{C.ASK_MEMORY}</li>
                <li><Linked line={C.ASK_KEY_NEEDED} word="Anthropic" href={C.ANTHROPIC_KEYS} /></li>
              </ul>
              <p className="manager-muted">{C.ASK_RESTART}</p>
            </>
          )}
          {busyLine}
          {error && !memory && <p role="alert" className="manager-error">{C.ASK_ERRORS[error]}</p>}
          {memory && (
            <div role="alert" className="manager-error">
              <p>{C.dockerHas(String(memory.memory_gb))}</p>
              <p>{memory.host === 'windows'
                ? <Linked line={C.MEMORY_NEXT.windows} word="WSL Settings" href={C.WSL_SETTINGS} /> : C.MEMORY_NEXT[memory.host]}</p>
            </div>
          )}
        </>
      )}
      {lines.length > 0 && (
        <ul className="manager-lines" ref={status} tabIndex={-1}>
          {lines.map((l) => (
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
      {phase === 'key' && <KeyField onSave={saveKey} note={heldRefused ? C.KEY_ERRORS[progress!.key_note as 'refused_kept' | 'refused_held'] : null} />}
      {phase === 'pair' && progress && (
        progress.code ? (
          <div className="manager-card">
            <h2 className="manager-sub">{C.CODE_HEAD}</h2>
            <p className="manager-pair-code"><span aria-hidden="true">{progress.code}</span><span className="sr-only">{spoken(progress.code)}</span></p>
            {minutes !== null && <p className="manager-muted">{C.codeLeft(minutes)}</p>}
            <p>{C.CODE_WHERE}</p>
          </div>
        ) : progress.code_gone ? <p>{C.CODE_GONE}</p> : null
      )}
      {phase === 'on' && (
        <>
          <p>{C.ASK_ON}</p>
          <p>{C.CHAT_NEXT}</p>
        </>
      )}
      <RemovalLine removal={removal} holdsFocus />
      {keyFailed && <p role="alert" className="manager-error">{C.KEY_NOT_REMOVED}</p>}
      <div className="manager-actions">
        {phase === 'off' && !adopted && !(memory && memory.host === 'linux') && (error
          ? <Button ref={onButton} busy={busy} onClick={turnOn}>{C.TRY_AGAIN}</Button>
          : kept ? <Button ref={onButton} busy={busy} onClick={turnOn}>{C.ASK_ON_AGAIN}</Button>
            : <Button ref={onButton} busy={busy} onClick={turnOn}>{C.ADD_ASK}</Button>)}
        {phase === 'pair' && progress && !progress.code && (
          <Button busy={busy} onClick={getCode}>{progress.code_gone ? C.NEW_CODE : C.GET_CODE}</Button>
        )}
        {(phase === 'pair' || phase === 'on') && (
          <a className="btn btn--primary" href={C.STEWARD_URL} target="_blank" rel="noopener noreferrer"><span className="btn__content"><span>{C.OPEN_STEWARD}</span></span></a>
        )}
        {phase === 'on' && onModel && <Button variant="quiet" onClick={onModel}>{C.ASK_MODEL}</Button>}
        {(phase === 'on' || (phase === 'key' && heldRefused)) && <Button variant="quiet" onClick={() => setAskingKey(true)}>{C.REMOVE_KEY}</Button>}
        {canOff && <Button ref={offButton} variant="quiet" busy={busy} onClick={() => setAsking(true)}>{C.TURN_OFF_ASK}</Button>}
        {phase !== null && <Button variant="quiet" onClick={onClose}>{C.BACK}</Button>}
      </div>
      <ConfirmSheet open={asking && canOff} title={C.OFF_ASK_Q} body={C.OFF_ASK_BODY} action={C.TURN_OFF_ASK} cancel={C.KEEP_ASK} variant="primary" busy={busy}
        onConfirm={() => void turnOff()} onClose={() => setAsking(false)} returnTo={toAction} />
      <ConfirmSheet open={askingKey} title={C.REMOVE_KEY_Q} body={C.REMOVE_KEY_BODY} action={C.REMOVE_KEY} busy={busy}
        onConfirm={() => void removeKey()} onClose={() => setAskingKey(false)} returnTo={removal.returnTo} />
    </SetupFrame>
  );
}

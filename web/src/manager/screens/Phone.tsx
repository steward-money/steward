import { Suspense, useEffect, useRef, useState } from 'react';
import { lazyScreen } from '../../lib/lazyScreen';
import { Button } from '../../ui/Button';
import { ConfirmSheet } from '../../ui/ConfirmSheet';
import { DrawnCheck } from '../../ui/scene/DrawnCheck';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { stepCaption } from '../../ui/scene/steps';
import { useChange } from '../busy';
import { managerFetch, type CheckStatus, type PhoneProgress } from '../api';
import * as C from '../copy';

// The code is drawn by a local encoder that only this screen loads.
const QrCode = lazyScreen(() => import('../../ui/QrCode').then((m) => ({ default: m.QrCode })));

const POLL_MS = 1000;
const SETTINGS_POLL_MS = 5000;
const QUICK_ASKS = 4;                // the asks at the quick pace after Check again
/** `2027-05-20` as `May 20, 2027`: the day is the manager's UTC day, shown as that day wherever this computer is. */
const dayLabel = (day: string) => new Date(`${day}T00:00:00Z`).toLocaleDateString('en-US', { month: 'long', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
const SIGN_IN_PREFIX = 'https://login.tailscale.com/a/';       // the manager checks the link too; a page never shows another

type Line = { id: string; text: string; done: boolean };

/** Phone access: the optional fifth step of the first run, and a button on Installed afterwards. The plain words first,
 *  then each line as it is done, Tailscale's sign-in link while it waits for one, the settings it still needs named, and
 *  the address with its code. `first` is the first run (its caption and Not now); `accountHref` is the account page this
 *  window just opened, kept here in case nothing opened. `openOff` opens on the question about turning it off. */
export function Phone({ first = false, accountHref = null, openOff = false, pollMs = POLL_MS, settingsPollMs = SETTINGS_POLL_MS, onClose }: {
  first?: boolean; accountHref?: string | null; openOff?: boolean; pollMs?: number; settingsPollMs?: number; onClose: () => void;
}) {
  const [progress, setProgress] = useState<PhoneProgress | null>(null);
  const [laptop, setLaptop] = useState(false);
  const [busy, setBusy] = useState(false);
  const { change, busyLine, finishButton } = useChange(pollMs);
  const [asking, setAsking] = useState(openOff);
  const [askingName, setAskingName] = useState(false);
  const [turnedOff, setTurnedOff] = useState(false);
  // What it was when it was turned off: one turned off while it waited on a sign-in needs one again, and one that never
  // joined the network has nothing to remove from Tailscale.
  const [offFrom, setOffFrom] = useState<PhoneProgress | null>(null);
  const offButton = useRef<HTMLButtonElement>(null);
  const onButton = useRef<HTMLButtonElement>(null);
  const status = useRef<HTMLUListElement>(null);
  const phase = progress?.phase ?? null;

  const look = () => { managerFetch<PhoneProgress>('/api/phone').then(setProgress, () => { /* the next poll tries again */ }); };

  // Every second while it works, every five seconds while it waits on a setting (every second for a few asks after Check
  // again, so what it finds shows at once), and once settled not at all.
  const [quick, setQuick] = useState(false);
  const quickLeft = useRef(0);
  const ms = (phase === 'settings' || phase === 'name_taken') && !quick ? settingsPollMs : phase === 'on' || phase === 'off' ? null : pollMs;
  useEffect(() => {
    let live = true;
    const ask = () => {
      managerFetch<PhoneProgress>('/api/phone').then((p) => {
        if (!live) return;
        setProgress(p);
        if (quickLeft.current > 0 && --quickLeft.current === 0) setQuick(false);
      }, () => { /* the next poll tries again */ });
    };
    ask();
    if (ms === null) return () => { live = false; };
    const id = window.setInterval(ask, ms);
    return () => { live = false; window.clearInterval(id); };
  }, [ms]);

  // Whether this is a laptop is the answer the check kept; it only adds a line.
  useEffect(() => {
    let live = true;
    managerFetch<CheckStatus>('/api/machine-check').then((s) => { if (live) setLaptop(s.data?.facts?.laptop === true); }, () => { /* no line */ });
    return () => { live = false; };
  }, []);

  async function send(path: string, body?: object, then?: Partial<PhoneProgress>) {
    setBusy(true);
    try {
      await change(path, { method: 'POST', ...(body ? { body: JSON.stringify(body) } : {}) });
      if (then) setProgress((p) => (p ? { ...p, error: null, ...then } : p));
      look();
    } catch { /* still where it was: the button is there to press again */ }
    setBusy(false);
  }
  const turnOn = () => { setTurnedOff(false); void send('/api/phone/on', undefined, { phase: 'starting' }); };
  const askAgain = () => { quickLeft.current = QUICK_ASKS; setQuick(true); void send('/api/phone/check'); };
  const useNumbered = () => {
    setAskingName(false);
    void send('/api/phone/use-name', undefined, { phase: 'starting' });
  };
  const move = () => { if (progress?.name) void send('/api/phone/move', { name: progress.name }, { phase: 'moving' }); };
  async function turnOff() {
    const from = progress;
    setBusy(true);
    try {
      await change('/api/phone/off', { method: 'POST' });
      setOffFrom(from);
      setTurnedOff(true);
      setProgress((p) => (p ? { ...p, phase: 'turning_off', error: null } : p));
      setAsking(false);
      look();
    } catch { /* still on: the confirm is there to press again */ }
    setBusy(false);
  }

  // Once it is off after being turned off, the button that turns it on again takes focus (the status line held it until then).
  useEffect(() => { if (phase === 'off' && turnedOff) onButton.current?.focus(); }, [phase, turnedOff]);
  useEffect(() => { if (phase === 'turning_off' && turnedOff) status.current?.focus(); }, [phase, turnedOff]);

  // The lines that stay: each is a check once done, and breathing dots while it runs.
  const lines: Line[] = [];
  if (progress) {
    const { phase: ph, tailnet, login_url: login } = progress;
    if (ph === 'turning_off') lines.push({ id: 'off', text: C.TURNING_OFF, done: false });
    else if (ph !== 'off') {
      lines.push({ id: 'ts', text: C.STARTING_TS, done: !(ph === 'starting' || (ph === 'sign_in' && !login)) });
      if (tailnet && ph !== 'sign_in' && ph !== 'starting') lines.push({ id: 'in', text: C.signedInAs(tailnet), done: true });
      if (ph === 'waiting') lines.push({ id: 'wait', text: C.phoneWaiting(progress.busy, progress.unfinished), done: false });
      if (ph === 'moving') lines.push({ id: 'move', text: C.MOVING_ADDRESS, done: false });
      if (ph === 'on' || ph === 'renamed') lines.push({ id: 'move', text: C.ON_NETWORK, done: true });
    }
  }
  const settled = phase === 'on' || phase === 'renamed';
  // Turn off is there whenever the sidecar runs and waits or works for Steward: its sign-in, its settings, or on.
  const canOff = settled || phase === 'sign_in' || phase === 'name_taken' || phase === 'settings';
  // With no address yet nothing reaches Steward through it and Steward doesn't restart, so it turns off without asking.
  const halfOn = !progress?.address && (phase === 'starting' || phase === 'sign_in' || phase === 'name_taken' || phase === 'settings');
  const offPressed = () => { if (progress?.address) setAsking(true); else void turnOff(); };
  // The first run's way on, at every step but its end: off goes on as it is, a half-on run is turned off first, and a
  // move (or a sign-in that expired with an address) is left as it is.
  async function notNow() {
    if (!halfOn) { onClose(); return; }
    setBusy(true);
    try {
      await change('/api/phone/off', { method: 'POST' });
      onClose();
    } catch { /* still where it was: Not now is there to press again */ }
    setBusy(false);
  }
  const error = progress?.error ?? null;
  const signIn = progress?.phase === 'sign_in' && progress.login_url?.startsWith(SIGN_IN_PREFIX) ? progress.login_url : null;
  // Where focus goes when the question closes: Turn phone access off again; after a confirm, the 'Turning phone access off'
  // list (neither button exists while it works), and the on-again button takes over once it is off.
  // After the name question: the list of what is happening, which takes the place of the question's own screen.
  const toProgress = () => status.current;
  const toAction = () => offButton.current ?? status.current ?? onButton.current;
  const [leadBefore = '', leadAfter = ''] = C.PHONE_LEAD.split(C.TAILSCALE);

  return (
    <SetupFrame scene={<SetupScene light="lit" path={settled} />} caption={first ? `${stepCaption(5)} · Optional` : undefined}
      heading={C.PHONE} headingId="manager-heading">
      {first && <p>{C.AFTER_ACCOUNT}{accountHref && <> <a href={accountHref} target="_blank" rel="noopener noreferrer">{C.OPEN_BY_HAND}</a></>}</p>}
      {progress === null && <div aria-busy="true" />}
      {phase === 'off' && !turnedOff && (
        <>
          <p>{leadBefore}<a href={C.TAILSCALE_HREF} target="_blank" rel="noopener noreferrer">{C.TAILSCALE}</a>{leadAfter}</p>
          <p className="manager-muted">{C.RESTART_LINE}</p>
        </>
      )}
      {phase === 'off' && turnedOff && (
        <>
          <p>{offFrom?.phase === 'sign_in' ? C.OFF_SHORT : C.OFF_LINE}</p>
          {!(offFrom?.phase === 'sign_in' && !offFrom.address) && (
            <p className="manager-muted">{C.REMOVE_FROM_TS_BEFORE}<a href={C.ADMIN_MACHINES} target="_blank" rel="noopener noreferrer">{C.ADMIN_CONSOLE}</a>.</p>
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
      {phase === 'waiting' && !progress?.busy && finishButton(progress?.unfinished)}
      {signIn && (
        <>
          <a className="btn btn--primary" href={signIn} target="_blank" rel="noopener noreferrer"><span className="btn__content"><span>{C.SIGN_IN}</span></span></a>
          <p className="manager-muted">{C.SIGN_IN_LINE}</p>
        </>
      )}
      {phase === 'name_taken' && progress?.device && (
        <>
          <p>{C.nameTaken(progress.device)}</p>
          <p>{C.NAME_TAKEN_FIX_BEFORE}<a href={C.ADMIN_MACHINES} target="_blank" rel="noopener noreferrer">{C.ADMIN_CONSOLE}</a>{C.NAME_TAKEN_FIX_AFTER}</p>
          <div className="manager-actions">
            <Button onClick={askAgain}>{C.CHECK_AGAIN}</Button>
            <Button variant="quiet" busy={busy} onClick={() => setAskingName(true)}>{C.useName(progress.device)}</Button>
          </div>
        </>
      )}
      {phase === 'settings' && progress && (
        <>
          <ul className="manager-missing">
            {progress.missing.map((m) => (
              <li key={m}>{C.MISSING[m][0]}<a href={C.MISSING_HREF[m]} target="_blank" rel="noopener noreferrer">{C.MISSING[m][1]}</a>{C.MISSING[m][2]}</li>
            ))}
          </ul>
          <div className="manager-actions"><Button variant="quiet" onClick={askAgain}>{C.CHECK_AGAIN}</Button></div>
        </>
      )}
      {phase === 'renamed' && progress?.name && (
        <div className="manager-card">
          <p>{C.renamed(progress.name)} {C.RENAMED_LINE}</p>
          <div className="manager-actions"><Button busy={busy} onClick={move}>{C.MOVE}</Button></div>
        </div>
      )}
      {(settled || phase === 'sign_in') && progress?.address && (
        <>
          <div className="manager-phone">
            <Suspense fallback={<div className="manager-qr-hold" aria-hidden="true" />}>
              <QrCode text={progress.address} label={C.ADDRESS_QR} />
            </Suspense>
            <div>
              <h2 className="manager-sub">{C.SCAN}</h2>
              <p className="manager-address">{progress.address}</p>
            </div>
          </div>
          <div className="manager-card">
            <h2 className="manager-sub">{C.ON_PHONE}</h2>
            <p>{C.ON_PHONE_LINE}</p>
          </div>
          <p className="manager-muted">{C.FIRST_VISIT}</p>
          {phase === 'on' && progress.key_expiry && (
            <p className="manager-muted">{C.signsOut(dayLabel(progress.key_expiry))}<a href={C.ADMIN_MACHINES} target="_blank" rel="noopener noreferrer">{C.ADMIN_CONSOLE}</a>.</p>
          )}
          {laptop && <p className="manager-muted">{C.LAPTOP_PHONE}</p>}
        </>
      )}
      {busyLine}
      {error && <p role="alert" className="manager-error">{C.PHONE_ERRORS[error]}</p>}
      <div className="manager-actions">
        {phase === 'off' && <Button ref={onButton} busy={busy} onClick={turnOn}>{error === 'waited' ? C.TURN_ON_AGAIN : error ? C.TRY_AGAIN : turnedOff ? C.TURN_ON_AGAIN : C.TURN_ON}</Button>}
        {canOff && <Button ref={offButton} variant="quiet" busy={busy && halfOn} onClick={offPressed}>{C.TURN_OFF}</Button>}
        {first && phase !== null && !settled && phase !== 'turning_off' && (
          <Button variant="quiet" busy={busy && halfOn} onClick={() => void notNow()}>{C.NOT_NOW}</Button>
        )}
        {settled && first && <Button onClick={onClose}>{C.DONE}</Button>}
        {!first && phase !== null && <Button variant="quiet" onClick={onClose}>{C.BACK}</Button>}
      </div>
      <ConfirmSheet open={askingName && phase === 'name_taken'} title={C.useName(progress?.device ?? '')} body={C.USE_NAME_LINE} action={C.useName(progress?.device ?? '')}
        variant="primary" busy={busy} onConfirm={useNumbered} onClose={() => setAskingName(false)} returnTo={toProgress} />
      <ConfirmSheet open={asking} title={C.OFF_CONFIRM} body={C.OFF_BODY} action={C.TURN_OFF} cancel={C.KEEP_ON} variant="primary" busy={busy}
        onConfirm={() => void turnOff()} onClose={() => setAsking(false)} returnTo={toAction} />
    </SetupFrame>
  );
}

import { useEffect, useState } from 'react';
import { collectHints } from '../hints';
import { Button } from '../../ui/Button';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { managerFetch, type RestoreDown, type UpdateState } from '../api';
import { useChange } from '../busy';
import * as C from '../copy';
import { UpdateNotice } from '../UpdateNotice';

const POLL_MS = 2000;
const BACKUP_CAPS = ['backups', 'restore'];
const RESET_CAPS = ['reset-password-stdin', 'people-json'];

// This window's own install, or an earlier one it manages, found on a later paste: Steward is not installed a second
// time. Start again starts the release the install was made with, even from a window of another release; replacing it
// is an update. What an install can do follows what its image says it can (caps): the buttons of project 3b show only
// when it can, and an older one is told that updating brings them. An install it only manages (adopted) is not started
// or stopped from here. Opened on its own install stopped, it asks once whether a restore on a new computer stopped
// partway, which keeps Steward down at every start, and leads to the screen that finishes it. The same for a Steward
// the manager found starting over and over with a folder of backups bound.
export function Installed({ running, tag = null, ownTag = null, caps = [], desktop = false, adopted = false, adoptedName = null, phone = null, ask = null, pollMs = POLL_MS, onCheck, onStart, onUpdate, onBackups, onReset, onPhone, onAsk, onRestore }: {
  running: boolean; tag?: string | null; ownTag?: string | null; caps?: string[]; desktop?: boolean; adopted?: boolean; adoptedName?: string | null; phone?: { on: boolean; address: string | null } | null; ask?: { on: boolean; kept: boolean; ready: boolean } | null; pollMs?: number;
  onCheck: () => void; onStart: () => void; onUpdate: (version: string) => void; onBackups?: () => void; onReset?: () => void; onPhone?: (turnOff: boolean) => void; onAsk?: (turnOff: boolean) => void; onRestore?: () => void;
}) {
  const [stopped, setStopped] = useState(false);
  const [busy, setBusy] = useState(false);
  const { change, busyLine } = useChange();
  const [update, setUpdate] = useState<UpdateState | null>(null);
  const [updating, setUpdating] = useState(false);
  const [released, setReleased] = useState(false);       // an adopted install this window no longer manages
  const [halfDone, setHalfDone] = useState<'partway' | 'looping' | null>(null);   // a restore on a new computer stopped partway
  const [windows, setWindows] = useState(false);     // the browser's hint says this computer runs Windows
  const up = running && !stopped;
  const checking = update?.checking ?? false;
  const unknown = update === null;

  // The update state when the screen opens, and every few seconds while a check runs.
  useEffect(() => {
    let live = true;
    const look = () => {
      managerFetch<UpdateState>('/api/update').then((u) => { if (live && u && typeof u.enabled === 'boolean') setUpdate(u); }, () => { /* no notice */ });
    };
    if (!unknown && !checking) return;
    look();
    if (!checking) return () => { live = false; };
    const id = window.setInterval(look, pollMs);
    return () => { live = false; window.clearInterval(id); };
  }, [unknown, checking, pollMs]);

  useEffect(() => {
    if (!desktop) return;
    let live = true;
    collectHints().then((h) => { if (live) setWindows(h.os === 'windows'); }, () => { /* no line */ });
    return () => { live = false; };
  }, [desktop]);

  // Once, for this window's own install found stopped: a runner of Steward's image says whether a restore is half done.
  const askDown = !running && !adopted && onRestore !== undefined;
  useEffect(() => {
    if (!askDown) return;
    let live = true;
    managerFetch<RestoreDown>('/api/restore-from/down').then((d) => {
      if (!live || d?.status?.state !== 'failed') return;
      if (d.status.refused === C.RESTORE_NEW_LOOPING) setHalfDone('looping');
      else if (C.RESTORE_NEW_HALTED.has(d.status.refused ?? '')) setHalfDone('partway');
    }, () => { /* no line */ });
    return () => { live = false; };
  }, [askDown]);

  async function post(path: '/api/stop' | '/api/start', then: () => void) {
    setBusy(true);
    try { await change(path, { method: 'POST' }); then(); } catch { /* still where it was: press again */ }
    setBusy(false);
  }

  async function toggle(on: boolean) {
    const before = update;
    setUpdate((u) => u && { ...u, enabled: on });
    try { await managerFetch('/api/settings', { method: 'PUT', body: JSON.stringify({ update_check: on }) }); }
    catch { setUpdate(before); }
  }

  async function start(version: string) {
    setUpdating(true);
    try { await change('/api/update', { method: 'POST', body: JSON.stringify({ version }) }); onUpdate(version); }
    catch { /* nothing started: the notice is still there to press again */ }
    setUpdating(false);
  }

  // Let go of an adopted install, or take it back: the record is all that changes, Docker is asked nothing.
  async function manage(letGo: boolean) {
    setBusy(true);
    try {
      await (letGo ? change('/api/adopt', { method: 'DELETE' })
        : change('/api/adopt', { method: 'POST', body: JSON.stringify({ name: adoptedName }) }));
      setReleased(letGo);
    } catch { /* still where it was: press again */ }
    setBusy(false);
  }

  const can = (needs: string[]) => needs.every((c) => caps.includes(c));
  if (released) {
    return (
      <SetupFrame scene={<SetupScene light="lit" />} caption={C.HERE} heading={C.INSTALLED} headingId="manager-heading">
        <p>{C.STOPPED_MANAGING}</p>
        {busyLine}
        <div className="manager-actions"><Button variant="quiet" busy={busy} onClick={() => void manage(false)}>{C.UNDO}</Button></div>
      </SetupFrame>
    );
  }
  return (
    <SetupFrame scene={<SetupScene light="lit" smoke={ask?.on === true && ask.ready} />} caption={C.HERE} heading={C.INSTALLED} headingId="manager-heading">
      <UpdateNotice update={update} busy={updating} onUpdate={(v) => void start(v)} />
      <p>{up ? C.RUNNING : C.STOPPED}</p>
      {halfDone && !up && onRestore && (
        <>
          <p role="alert" className="manager-error">{halfDone === 'looping' ? C.KEEPS_STOPPING : C.RESTORE_STOPPED_PARTWAY}</p>
          <div className="manager-actions"><Button onClick={onRestore}>{C.RESTORE_FROM_BACKUP}</Button></div>
        </>
      )}
      {adopted && <p className="manager-muted">{C.MANAGED_HERE}</p>}
      {tag && ownTag && tag !== ownTag && <p>{C.otherRelease(ownTag, tag)}</p>}
      {busyLine}
      <div className="manager-actions">
        {up && <a className="btn btn--primary" href={C.STEWARD_URL} target="_blank" rel="noopener noreferrer"><span className="btn__content"><span>{C.OPEN_STEWARD}</span></span></a>}
        {onBackups && can(BACKUP_CAPS) && <Button variant="quiet" onClick={onBackups}>{C.BACKUPS}</Button>}
        {onReset && can(RESET_CAPS) && <Button variant="quiet" onClick={onReset}>{C.RESET}</Button>}
        <Button variant="quiet" onClick={onCheck}>{C.CHECK_THIS}</Button>
        {!adopted && (up
          ? <Button variant="quiet" busy={busy} onClick={() => void post('/api/stop', () => setStopped(true))}>{C.STOP}</Button>
          : <Button variant="quiet" busy={busy} onClick={() => void post('/api/start', onStart)}>{C.START_AGAIN}</Button>)}
        {adopted && adoptedName && <Button variant="quiet" busy={busy} onClick={() => void manage(true)}>{C.STOP_MANAGING}</Button>}
      </div>
      {onPhone && !adopted && phone && (phone.on && phone.address ? (
        <div className="manager-card">
          <h2 className="manager-sub">{C.PHONE}</h2>
          <p className="manager-address">{phone.address}</p>
          <div className="manager-actions">
            <Button variant="quiet" onClick={() => onPhone(false)}>{C.SHOW_CODE}</Button>
            <Button variant="quiet" onClick={() => onPhone(true)}>{C.TURN_OFF}</Button>
          </div>
        </div>
      ) : <div className="manager-actions"><Button variant="quiet" onClick={() => onPhone(false)}>{C.PHONE}</Button></div>)}
      {/* Turned on in the record: on and smoking once its gateway has a key and is paired; before then not ready yet.
          Open Ask goes to the step that is next (the key, the code, a model), Turn Ask off to the question about it. */}
      {onAsk && !adopted && ask && (ask.on ? (
        <div className="manager-card">
          <h2 className="manager-sub">{C.ASK}</h2>
          <p>{ask.ready ? C.ASK_ON : C.ASK_NOT_READY}</p>
          <div className="manager-actions">
            <Button variant="quiet" onClick={() => onAsk(false)}>{C.OPEN_ASK}</Button>
            <Button variant="quiet" onClick={() => onAsk(true)}>{C.TURN_OFF_ASK}</Button>
          </div>
        </div>
      ) : <div className="manager-actions"><Button variant="quiet" onClick={() => onAsk(false)}>{ask.kept ? C.ASK_ON_AGAIN : C.ASK}</Button></div>)}
      {onAsk && adopted && ask && (
        <p className="manager-muted">{C.ASK_ADOPTED} <a href={C.GATEWAY_GUIDE} target="_blank" rel="noopener noreferrer">{C.GATEWAY_GUIDE_LINK}</a></p>
      )}
      {desktop && (
        <p className="manager-muted">
          {C.STARTS_WITH_DOCKER_BEFORE}<a href={C.STARTS_WITH_DOCKER_HREF} target="_blank" rel="noopener noreferrer">{C.STARTS_WITH_DOCKER_LINK}</a>{C.STARTS_WITH_DOCKER_AFTER}
        </p>
      )}
      {desktop && !adopted && (
        <p className="manager-muted">
          {C.INSIDE_DOCKER} <a href={C.REMOVE_GUIDE} target="_blank" rel="noopener noreferrer">{C.REMOVE_GUIDE_LINK}</a>
        </p>
      )}
      {desktop && !adopted && windows && <p className="manager-muted">{C.ONE_USER}</p>}
      {up && caps.length === 0 && <p className="manager-muted">{C.NEEDS_UPDATE}</p>}
      {update && (
        <label className="manager-switch">
          <input type="checkbox" role="switch" aria-labelledby="manager-check" aria-describedby="manager-check-line" checked={update.enabled} onChange={(e) => void toggle(e.target.checked)} />
          <span>
            <b id="manager-check">{C.CHECK_UPDATES}</b>
            <span id="manager-check-line" className="manager-muted">
              {C.CHECK_LINE_BEFORE}<a href={C.CHECK_LINE_LINK_HREF} target="_blank" rel="noopener noreferrer">{C.CHECK_LINE_LINK}</a>{C.CHECK_LINE_AFTER}
            </span>
          </span>
        </label>
      )}
    </SetupFrame>
  );
}

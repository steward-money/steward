import { Button } from '../ui/Button';
import type { UpdateState } from './api';
import * as C from './copy';

// The newer release, said once the manager has checked its signature. Nothing shows while a check runs, when the check
// is off, or when nothing newer is out. An install updated by hand is told how, not given the button.
export function UpdateNotice({ update, busy = false, onUpdate }: {
  update: UpdateState | null; busy?: boolean; onUpdate: (version: string) => void;
}) {
  if (!update || !update.enabled || update.checking || !update.notice) return null;
  const { version, notes_url } = update.notice;
  return (
    <div className="manager-notice">
      <p>{C.updateOut(version)}</p>
      <div className="manager-actions">
        <a className="btn btn--quiet" href={notes_url} target="_blank" rel="noopener noreferrer"><span className="btn__content"><span>{C.WHATS_NEW}</span></span></a>
        {update.by_hand
          ? <a className="btn btn--primary" href={C.UPDATE_BY_HAND_HREF} target="_blank" rel="noopener noreferrer"><span className="btn__content"><span>{C.UPDATE_BY_HAND}</span></span></a>
          : <Button busy={busy} onClick={() => onUpdate(version)}>{C.UPDATE}</Button>}
      </div>
    </div>
  );
}

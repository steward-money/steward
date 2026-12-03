import { useEffect, useState, type FormEvent } from 'react';
import { ApiError } from '../../api/client';
import { fieldError } from '../../lib/formErrors';
import { dateLabelFromIso } from '../../lib/format';
import { today } from '../../lib/today';
import { Button } from '../../ui/Button';
import { Field } from '../../ui/Field';
import { Notice } from '../../ui/Notice';
import { DrawnCheck } from '../../ui/scene/DrawnCheck';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { Sheet } from '../../ui/Sheet';
import { showSpareKey, useSpareKeyStatus, type ShownKey } from './api';
import * as C from './copy';
import './sparekey.css';

/** Hands the text to the browser as a file, through a temporary link. */
function download(name: string, text: string): void {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/plain' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/** Your spare key, in the first run and in Settings (spec 8.3, S18). The key lives in this component's state only, never
 *  in the query cache: it is cleared on Done and when the panel goes away, and what stays is the line saying when it was
 *  shown. Where Steward isn't on this computer the panel says where to go and shows nothing else.
 *  `onDone` runs after Done (the first run goes on from there). */
export function SpareKeyPanel({ onLater, onDone }: { onLater?: () => void; onDone?: () => void }) {
  const status = useSpareKeyStatus();
  const [asking, setAsking] = useState(false);
  const [password, setPassword] = useState('');
  const [wrong, setWrong] = useState<string | undefined>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [key, setKey] = useState<ShownKey | null>(null);
  const [shownAt, setShownAt] = useState<string | null>(null);
  useEffect(() => () => { setKey(null); }, []);

  if (!status.data) return <div className="spare-key" aria-busy="true" />;
  if (!status.data.here) return <div className="spare-key"><p>{C.NOT_HERE}</p></div>;
  const when = shownAt ?? status.data.shown_at;

  function close() {
    setAsking(false);
    setPassword('');
    setWrong(undefined);
    setError('');
  }
  async function show(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError('');
    setWrong(undefined);
    try {
      const shown = await showSpareKey(password);
      setKey(shown);
      setShownAt(shown.shown_at);
      close();
    } catch (err) {
      const field = fieldError(err, 'password');
      if (field) setWrong(field);
      else setError(err instanceof ApiError ? err.message : C.DIDNT_FINISH);
    }
    setBusy(false);
  }
  function done() {
    setKey(null);
    onDone?.();
  }

  if (key) {
    return (
      <div className="spare-key">
        <div className="spare-key-print">
          <h2 className="spare-key__print-only">{C.PRINT_HEADING}</h2>
          <p className="spare-key__print-only">{dateLabelFromIso(key.shown_at, today())}</p>
          <ol className="spare-key__groups" aria-label={C.KEY_LABEL}>
            {key.groups.map((g, i) => <li key={i}>{g}</li>)}
          </ol>
          <p className="spare-key__print-only">{C.COPY_OF}</p>
        </div>
        <div className="spare-key__actions">
          <Button variant="quiet" onClick={() => download(key.file_name, key.file_text)}>{C.SAVE_FILE}</Button>
          <Button variant="quiet" onClick={() => window.print()}>{C.PRINT}</Button>
          <Button onClick={done}>{C.DONE}</Button>
        </div>
      </div>
    );
  }
  return (
    <div className="spare-key">
      <p>{C.LEDE}</p>
      {when && (
        <p className="spare-key__stays">
          <DrawnCheck drawn />
          <span>{C.shownLine(dateLabelFromIso(when, today()))}</span>
        </p>
      )}
      <Button onClick={() => setAsking(true)}>{C.SAVE}</Button>
      <p className="spare-key__line">{C.SAVE_LINE}</p>
      <p className="spare-key__line">{C.ASKS_FIRST}</p>
      {onLater && <button type="button" className="link" onClick={onLater}>{C.LATER}</button>}
      <Sheet open={asking} onClose={close} title={C.SHEET_TITLE}>
        <form className="spare-key-sheet" onSubmit={(e) => void show(e)}>
          <p>{C.SHEET_LINE}</p>
          <Field label={C.YOUR_PASSWORD} error={wrong}>
            <input type="password" autoComplete="current-password" value={password} onChange={(e) => { setPassword(e.target.value); setWrong(undefined); }} />
          </Field>
          {error && <Notice tone="error">{error}</Notice>}
          <Button type="submit" busy={busy} disabled={!password}>{C.SHOW_KEY}</Button>
        </form>
      </Sheet>
    </div>
  );
}

/** The first run's Your spare key step (spec 8.3): Later, in Settings and Continue both go on to Steward is home. Here
 *  rather than in a file of its own so the welcome's lazy import names one chunk less. */
export function KeyStep({ onNext, caption }: { onNext: () => void; caption?: string }) {
  const [shown, setShown] = useState(false);
  return (
    <SetupFrame scene={<SetupScene light="lit" />} caption={caption} heading={C.TITLE} headingId="welcome-key-h">
      <SpareKeyPanel onLater={shown ? undefined : onNext} onDone={() => setShown(true)} />
      {shown && <Button onClick={onNext}>{C.CONTINUE}</Button>}
    </SetupFrame>
  );
}

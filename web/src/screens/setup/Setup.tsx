import { SetupWindowHelp } from '../../ui/SetupWindowHelp';
import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useState, type FormEvent } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { api, ApiError, json } from '../../api/client';
import { registerThisDevice, supported } from '../../auth/passkeys';
import { USERNAME } from '../../lib/copy';
import { deviceLabel } from '../../lib/device';
import { Button } from '../../ui/Button';
import { Field } from '../../ui/Field';
import { NewPassword, newPasswordProblem } from '../../ui/NewPassword';
import { Notice } from '../../ui/Notice';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { noteFromManager, openedByManager, stepCaption } from '../../ui/scene/steps';
import { fieldError } from '../../lib/formErrors';
import * as C from './copy';
import { Restore } from './Restore';
import './setup.css';

type Stage = 'checking' | 'form' | 'gone' | 'passkey';

/** The page `steward setup`'s one-time link opens (release spec 2026-11-05, section 6). The token rides in the
 *  fragment, so the browser never sends it in an address; the page reads it once, takes it out of the address bar and
 *  history, and sends it only in a JSON body. After the account it lands on Home, where the welcome opens. A passkey is
 *  offered first only at an https address, the final one; at http://localhost there is none (spec D20, C12). */
export default function Setup() {
  const loc = useLocation();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [token] = useState(() => { noteFromManager(loc.search); return loc.hash.replace(/^#/, ''); });
  const managed = openedByManager();
  const [restoring, setRestoring] = useState(() => new URLSearchParams(loc.search).get('restore') === '1');
  const [stage, setStage] = useState<Stage>(token ? 'checking' : 'gone');
  const [gone, setGone] = useState(token ? '' : C.NO_LINK);
  const [name, setName] = useState('');
  const [username, setUsername] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [again, setAgain] = useState('');
  const [fields, setFields] = useState<Record<string, string | undefined>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const device = deviceLabel(navigator.userAgent);

  useEffect(() => {
    if (loc.hash) navigate({ pathname: loc.pathname, search: loc.search, hash: '' }, { replace: true });
  }, [loc.hash, loc.pathname, loc.search, navigate]);

  useEffect(() => {
    if (!token) return;
    let live = true;
    api('/api/setup/check', json({ token })).then(
      () => { if (live) setStage('form'); },
      (e: unknown) => { if (live) { setGone(e instanceof ApiError ? e.message : C.LINK_GONE); setStage('gone'); } },
    );
    return () => { live = false; };
  }, [token]);

  function home() {
    qc.removeQueries({ queryKey: ['me'] });   // Home asks again, so it never sees an answer from before the account
    navigate('/', { replace: true });
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (newPasswordProblem(password, again)) return;
    setBusy(true);
    setError('');
    setFields({});
    try {
      await api('/api/setup', json({ token, display_name: name, username, email, password, device_label: device }));
      if (supported() && window.location.protocol === 'https:') { setStage('passkey'); setBusy(false); } else home();
    } catch (err) {
      const named = { display_name: fieldError(err, 'display_name'), username: fieldError(err, 'username'), email: fieldError(err, 'email'), password: fieldError(err, 'password') };
      if (Object.values(named).some(Boolean)) setFields(named);
      else setError(err instanceof ApiError ? err.message : C.DIDNT_FINISH);
      setBusy(false);
    }
  }

  async function addPasskey() {
    setBusy(true);
    setError('');
    try {
      await registerThisDevice(device, password);
      home();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : C.DIDNT_FINISH);
      setBusy(false);
    }
  }

  const frame = (children: React.ReactNode, heading = C.HEADING) => (
    <main className="setup-page">
      <SetupFrame scene={<SetupScene light="warming" />} caption={managed ? stepCaption(3) : undefined} heading={heading} headingId="setup-heading">{children}</SetupFrame>
    </main>
  );
  if (stage === 'checking') return frame(<div aria-busy="true" />);
  if (stage === 'gone') return frame(<><Notice tone="error">{managed ? C.LINK_GONE_MANAGED : <WithCommand text={gone} />}</Notice>{managed && <SetupWindowHelp />}</>);
  if (stage === 'passkey') {
    return frame(
      <>
        <p>{C.PASSKEY_LEDE}</p>
        {error && <Notice tone="error">{error}</Notice>}
        <Button className="btn--block" busy={busy} onClick={addPasskey}>{C.ADD_PASSKEY}</Button>
        <Button variant="quiet" className="btn--block" onClick={home}>{C.NOT_NOW}</Button>
      </>,
      C.PASSKEY_HEADING,
    );
  }
  if (restoring) {
    return frame(<Restore token={token} managed={managed} onBack={() => setRestoring(false)} />, C.RESTORE_HEADING);
  }
  const clear = (k: string) => setFields((f) => ({ ...f, [k]: undefined }));
  return frame(
    <form onSubmit={submit}>
      <Field label={C.YOUR_NAME} error={fields.display_name}>
        <input autoComplete="name" value={name} onChange={(e) => { setName(e.target.value); clear('display_name'); }} />
      </Field>
      <Field label={USERNAME} error={fields.username}>
        <input autoComplete="username" autoCapitalize="none" value={username} onChange={(e) => { setUsername(e.target.value); clear('username'); }} />
      </Field>
      <Field label={C.EMAIL_LABEL} hint={C.EMAIL_HINT} error={fields.email}>
        <input type="email" autoComplete="email" value={email} onChange={(e) => { setEmail(e.target.value); clear('email'); }} />
      </Field>
      <NewPassword value={password} again={again} error={fields.password}
        onChange={(v) => { setPassword(v); clear('password'); }} onAgainChange={setAgain} />
      {error && <Notice tone="error">{error}</Notice>}
      <Button type="submit" className="btn--block" busy={busy}>{C.MAKE_ACCOUNT}</Button>
      <Button variant="quiet" className="btn--block" onClick={() => setRestoring(true)}>{C.RESTORE_LINK}</Button>
    </form>,
  );
}

/** The words with the setup command, wherever it appears, set as code. */
function WithCommand({ text }: { text: string }) {
  const [before, ...rest] = text.split(C.SETUP_COMMAND);
  if (!rest.length) return <>{text}</>;
  return <>{before}<code>{C.SETUP_COMMAND}</code>{rest.join(C.SETUP_COMMAND)}</>;
}

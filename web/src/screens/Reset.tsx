import { useState, type FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { api, ApiError, json } from '../api/client';
import { fieldError } from '../lib/formErrors';
import { CHANGE_PASSWORD, CHOOSE_PASSWORD, FORGOT, INVITE_LEDE, NEW_PASSWORD, NEW_PASSWORD_AGAIN, PASSWORD_CHANGED, RESET_LEDE, RESET_NO_LINK, SIGN_IN } from '../lib/copy';
import { Button } from '../ui/Button';
import { NewPassword, newPasswordProblem } from '../ui/NewPassword';
import { Notice } from '../ui/Notice';
import { AuthPanel } from './AuthPanel';

/** The page the emailed reset or invite link opens. With no token in the address (a mail app that cut the link, a
 *  bookmark) it says so before any form, and a link the server finds gone drops the form; both lead to Forgot your
 *  password for a new link (#19). */
export default function Reset() {
  const [params] = useSearchParams();
  const token = params.get('token') ?? '';
  const invite = params.get('invite') === '1';
  const heading = invite ? CHOOSE_PASSWORD : CHANGE_PASSWORD;
  const lede = invite ? INVITE_LEDE : RESET_LEDE;
  const [password, setPassword] = useState('');
  const [again, setAgain] = useState('');
  const [fieldMsg, setFieldMsg] = useState<string | undefined>();
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState('');
  const [gone, setGone] = useState(token ? '' : RESET_NO_LINK);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (newPasswordProblem(password, again)) return;
    setBusy(true);
    setError('');
    setFieldMsg(undefined);
    try {
      await api('/api/auth/reset', json({ token, password }));
      setDone(true);
    } catch (err) {
      if (err instanceof ApiError && (err.body as { gone?: unknown } | null)?.gone === true) setGone(err.message);
      else if (fieldError(err, 'password')) setFieldMsg(fieldError(err, 'password'));
      else setError(err instanceof ApiError ? err.message : "That didn't finish. Try again.");
    }
    setBusy(false);
  }

  if (done) {
    return (
      <AuthPanel heading={heading} lede={lede}>
        <Notice>{PASSWORD_CHANGED}</Notice>
        <Link className="login__forgot" to="/login">{SIGN_IN}</Link>
      </AuthPanel>
    );
  }
  if (gone) {
    return (
      <AuthPanel heading={heading} lede={lede}>
        <Notice tone={token ? 'error' : 'info'}>{gone}</Notice>
        <Link className="login__forgot" to="/forgot">{FORGOT}</Link>
      </AuthPanel>
    );
  }
  return (
    <AuthPanel heading={heading} lede={lede}>
      <form onSubmit={submit}>
        <NewPassword value={password} again={again} error={fieldMsg} label={NEW_PASSWORD} againLabel={NEW_PASSWORD_AGAIN}
          onChange={(v) => { setPassword(v); setFieldMsg(undefined); }} onAgainChange={setAgain} />
        {error && <Notice tone="error">{error}</Notice>}
        <Button type="submit" className="btn--block" busy={busy}>{heading}</Button>
      </form>
    </AuthPanel>
  );
}

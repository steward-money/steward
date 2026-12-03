import { useEffect, useState, type FormEvent } from 'react';
import { useRemoval } from '../../lib/useRemoval';
import { Button } from '../../ui/Button';
import { ConfirmSheet } from '../../ui/ConfirmSheet';
import { Field } from '../../ui/Field';
import { NewPassword, newPasswordProblem } from '../../ui/NewPassword';
import { RemovalLine } from '../../ui/RemovalLine';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { ManagerError, managerFetch, type Member } from '../api';
import * as C from '../copy';

// Set a new password for one person in the household, with Steward's own reset: it signs them out everywhere and removes
// their passkeys. The password lives only in this component's state, and is cleared when it is done, when Steward
// refuses it and when the screen closes. Steward's list check is not asked here: the window has no way to ask it.
export function ResetPassword({ onBack }: { onBack: () => void }) {
  const [people, setPeople] = useState<Member[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [who, setWho] = useState('');
  const [password, setPassword] = useState('');
  const [again, setAgain] = useState('');
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [weak, setWeak] = useState<string | undefined>(undefined);
  const [done, setDone] = useState(false);
  const removal = useRemoval();
  const [failed, setFailed] = useState<string | null>(null);

  const load = () => {
    managerFetch<Member[]>('/api/members').then(
      (m) => { if (Array.isArray(m)) { setPeople(m); setWho((w) => (m.some((p) => p.username === w) ? w : (m[0]?.username ?? ''))); } },
      () => setProblem(C.NO_HOUSEHOLD),
    );
  };
  useEffect(load, []);

  const clear = () => { setPassword(''); setAgain(''); };
  const name = people?.find((p) => p.username === who)?.display_name ?? '';

  function ask(e: FormEvent) {
    e.preventDefault();
    if (!who || password === '' || newPasswordProblem(password, again) !== null) return;
    setDone(false);
    setFailed(null);
    removal.clear();
    setWeak(undefined);
    setAsking(true);
  }

  async function reset() {
    setBusy(true);
    const who_ = who;
    const sent = password;
    try {
      await managerFetch('/api/reset-password', { method: 'POST', body: JSON.stringify({ username: who_, password: sent }) });
      setDone(true);
      removal.removed(C.resetDone(name));
    } catch (err) {
      const code = err instanceof ManagerError ? err.code : undefined;
      if (code === 'weak' && err instanceof ManagerError && err.detail) setWeak(err.detail);
      else if (code === 'no_user') { setFailed(C.NO_USER); load(); }
      else setFailed(C.RESET_FAILED);
    }
    clear();
    setAsking(false);
    setBusy(false);
  }

  const leave = () => { clear(); onBack(); };

  return (
    <SetupFrame scene={<SetupScene light="lit" />} caption={C.HERE} heading={C.RESET} headingId="manager-heading">
      {problem && <p role="alert" className="manager-error">{problem}</p>}
      {people && (
        <form className="manager-form" onSubmit={ask}>
          <Field label={C.WHOSE}>
            <select value={who} onChange={(e) => { setWho(e.target.value); setDone(false); removal.clear(); }}>
              {people.map((p) => <option key={p.username} value={p.username}>{`${p.display_name} (${p.username})`}</option>)}
            </select>
          </Field>
          <NewPassword value={password} again={again} onChange={(v) => { setPassword(v); setWeak(undefined); }} onAgainChange={setAgain}
            error={weak} label={C.NEW_PASSWORD} againLabel={C.NEW_PASSWORD_AGAIN} listCheck={false} />
          <p className="manager-muted">{C.SIGNS_OUT}</p>
          <div className="manager-actions">
            <Button type="submit">{C.RESET_BUTTON}</Button>
          </div>
        </form>
      )}
      <RemovalLine removal={removal} holdsFocus />
      {done && (
        <div className="manager-actions">
          <a className="btn btn--primary" href={C.STEWARD_URL} target="_blank" rel="noopener noreferrer"><span className="btn__content"><span>{C.OPEN_STEWARD}</span></span></a>
        </div>
      )}
      {failed && <p role="alert" className="manager-error">{failed}</p>}
      <div className="manager-actions"><Button variant="quiet" onClick={leave}>{C.BACK_TO_STEWARD}</Button></div>

      <ConfirmSheet open={asking} title={C.confirmReset(name)} action={C.RESET_BUTTON} busy={busy}
        onConfirm={() => void reset()} onClose={() => setAsking(false)} returnTo={removal.returnTo} />
    </SetupFrame>
  );
}

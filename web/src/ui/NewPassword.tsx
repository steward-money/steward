import { useEffect, useRef, useState, type ComponentPropsWithoutRef } from 'react';
import { HIDE, MATCHES, NO_MATCH, PASSWORD, PASSWORD_AGAIN, PASSWORD_HINT, SHOW, SHOW_PASSWORD, SHOW_PASSWORD_AGAIN, TOO_COMMON } from '../lib/copy';
import { useDebouncedRequest } from '../lib/useDebouncedRequest';
import { Field } from './Field';
import { Meter, passwordLevel } from './Meter';
import './NewPassword.css';

/** For a form's submit handler: it doesn't send while the two differ. */
export function newPasswordProblem(value: string, again: string): 'mismatch' | null {
  return value === again ? null : 'mismatch';
}

/** A password input with its own Show/Hide button. Field hands it the id and the aria props; they belong on the input. */
function PasswordInput({ shown, onToggle, toggleLabel, ...input }: { shown: boolean; onToggle: () => void; toggleLabel: string } & ComponentPropsWithoutRef<'input'>) {
  return (
    <span className="pwbox">
      <input {...input} type={shown ? 'text' : 'password'} autoComplete="new-password" />
      <button type="button" className="pwbox__toggle" aria-label={toggleLabel} aria-pressed={shown} onClick={onToggle}>
        {shown ? HIDE : SHOW}
      </button>
    </span>
  );
}

type Props = {
  value: string;
  again: string;
  onChange: (v: string) => void;
  onAgainChange: (v: string) => void;
  /** A server refusal of the password, shown on the first field. */
  error?: string;
  label?: string;
  againLabel?: string;
  autoFocus?: boolean;
  /** Ask Steward's list check as the person pauses; off where there is no Steward to ask (the setup window). */
  listCheck?: boolean;
};

/** The new-password pair wherever a password is set: typed twice, each with Show/Hide, a quiet length meter, and the
 *  list check (spec 7.4) run as the person pauses. */
export function NewPassword({ value, again, onChange, onAgainChange, error, label = PASSWORD, againLabel = PASSWORD_AGAIN, autoFocus, listCheck = true }: Props) {
  const [shown, setShown] = useState(false);
  const [shownAgain, setShownAgain] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const root = useRef<HTMLDivElement>(null);

  // The mismatch is said after a submit, not while the person is still typing the second one. Capture phase, so this
  // lands before Field's focus-the-first-invalid check.
  useEffect(() => {
    const on = (e: Event) => {
      if (e.target instanceof HTMLFormElement && e.target.contains(root.current)) setSubmitted(true);
    };
    document.addEventListener('submit', on, true);
    return () => document.removeEventListener('submit', on, true);
  }, []);

  const check = useDebouncedRequest<{ common: boolean }>(
    listCheck && [...value].length >= 12
      ? { key: value, run: async (signal) => {
          // Loaded when asked, so the setup window (listCheck off) never carries Steward's API client.
          const { api, json } = await import('../api/client');
          return api('/api/password-check', { ...json({ password: value }), signal });
        } }
      : null,
  );
  const common = check.key === value && check.data ? check.data.common : null;
  const mismatch = newPasswordProblem(value, again) === 'mismatch';

  return (
    <div className="newpw" ref={root}>
      <Field label={label} error={common ? TOO_COMMON : error}>
        <PasswordInput value={value} autoFocus={autoFocus} shown={shown} toggleLabel={SHOW_PASSWORD}
          onToggle={() => setShown((s) => !s)} onChange={(e) => onChange(e.target.value)} />
      </Field>
      <Meter level={passwordLevel(value, common)} />
      <p className="field__hint">{PASSWORD_HINT}</p>
      <Field label={againLabel} error={submitted && mismatch ? NO_MATCH : undefined}>
        <PasswordInput value={again} shown={shownAgain} toggleLabel={SHOW_PASSWORD_AGAIN}
          onToggle={() => setShownAgain((s) => !s)} onChange={(e) => onAgainChange(e.target.value)} />
      </Field>
      {value !== '' && !mismatch && <p className="newpw__ok">{MATCHES}</p>}
    </div>
  );
}

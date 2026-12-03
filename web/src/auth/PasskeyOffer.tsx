import { useState } from 'react';
import { ApiError } from '../api/client';
import { deviceLabel } from '../lib/device';
import { ADD_PASSKEY, NOT_NOW, OFFER_LINE, offerTitle, PASSKEY_ADDED } from '../lib/copy';
import { Button } from '../ui/Button';
import { Notice } from '../ui/Notice';
import { registerThisDevice, supported } from './passkeys';

/** 'declined' once Not now is pressed on this device. */
export const OFFER_KEY = 'steward-passkey-offer';
const ALREADY = 'This device already has a Steward passkey for you. Sign in with it.';

/** Whether a password sign-in should lead to the passkey offer: passkeys bind here, the page is on https, the browser
 *  has a platform authenticator, and this device hasn't said Not now. Storage that throws counts as not declined. */
export async function shouldOffer(here: boolean, w: Window = window): Promise<boolean> {
  if (!here || w.location.protocol !== 'https:' || !supported()) return false;
  try {
    const pkc = (w as unknown as { PublicKeyCredential?: { isUserVerifyingPlatformAuthenticatorAvailable?: () => Promise<boolean> } }).PublicKeyCredential;
    if (!(await pkc?.isUserVerifyingPlatformAuthenticatorAvailable?.())) return false;
  } catch {
    return false;
  }
  try { return w.localStorage.getItem(OFFER_KEY) !== 'declined'; } catch { return true; }
}

export function PasskeyOffer({ password, onDone }: { password: string; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [added, setAdded] = useState(false);
  const [error, setError] = useState('');
  const phone = typeof window.matchMedia === 'function' && window.matchMedia('(pointer: coarse)').matches;

  async function add() {
    setBusy(true);
    setError('');
    try {
      await registerThisDevice(deviceLabel(navigator.userAgent), password);
      setAdded(true);
      onDone();
    } catch (e) {
      const message = e instanceof ApiError ? e.message : '';
      if (message === ALREADY) { onDone(); return; }
      setError(message || "That didn't finish. Try again.");
      setBusy(false);
    }
  }
  function notNow() {
    try { window.localStorage.setItem(OFFER_KEY, 'declined'); } catch { /* the answer just isn't kept */ }
    onDone();
  }

  return (
    <div className="login__offer">
      <h2 className="login__heading">{offerTitle(phone)}</h2>
      <p>{OFFER_LINE}</p>
      {added ? <Notice>{PASSKEY_ADDED}</Notice> : (
        <>
          <Button className="btn--block" busy={busy} onClick={add}>{ADD_PASSKEY}</Button>
          {error && <Notice tone="error">{error}</Notice>}
          <Button variant="quiet" className="btn--block" disabled={busy} onClick={notNow}>{NOT_NOW}</Button>
        </>
      )}
    </div>
  );
}

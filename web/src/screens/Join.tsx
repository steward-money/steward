import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useState, type FormEvent } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { api, ApiError, json } from '../api/client';
import { freshMe } from '../api/hooks';
import { bookHref } from '../book/BookContext';
import { joinWithPasskey, supported } from '../auth/passkeys';
import {
  AGAIN_TITLE, JOIN, JOIN_GONE, JOIN_LINE, JOIN_NO_PASSKEYS, JOIN_NOT_HERE, YOUR_NAME, joinTitle,
} from '../lib/copy';
import { deviceLabel } from '../lib/device';
import { Button } from '../ui/Button';
import { Field } from '../ui/Field';
import { Notice } from '../ui/Notice';
import { SetupFrame } from '../ui/scene/SetupFrame';
import { SetupScene } from '../ui/scene/SetupScene';
import './setup/setup.css';

export const JOIN_TOKEN_KEY = 'steward-join-token';
const TOKEN_SHAPE = /^[A-Za-z0-9_-]{20,128}$/;

/** The invite token rides in the address fragment, so no request or log line carries it. A fragment that looks like a
 *  token is kept for this tab (a reload still works) and removed from the address bar and history; without one, the
 *  kept token is used. Storage that throws keeps the token for this load only. */
export function takeJoinToken(loc: Location, hist: History, store: Storage | null): string | null {
  const fragment = loc.hash.replace(/^#/, '');
  if (TOKEN_SHAPE.test(fragment)) {
    try { store?.setItem(JOIN_TOKEN_KEY, fragment); } catch { /* kept for this load only */ }
    hist.replaceState(null, '', loc.pathname);
    return fragment;
  }
  try {
    const kept = store?.getItem(JOIN_TOKEN_KEY) ?? null;
    return kept && TOKEN_SHAPE.test(kept) ? kept : null;
  } catch {
    return null;
  }
}

function sessionStore(): Storage | null {
  try { return window.sessionStorage; } catch { return null; }
}
function forget() {
  try { sessionStore()?.removeItem(JOIN_TOKEN_KEY); } catch { /* nothing kept */ }
}

type Stage = 'checking' | 'form' | 'joining' | 'gone' | 'not_here' | 'unsupported';
type Link = { book: string; inviter: string; name: string; again: boolean };

/** The page an invite link opens (project 5): a new member picks the name Steward calls them, adds a passkey on this
 *  phone, and lands in the book. There is no password. An invite again (a lost phone) shows the name and only adds
 *  this phone. The page works only at the phone's address, so anywhere else the server answers not_here. */
export default function Join() {
  const navigate = useNavigate();
  const loc = useLocation();
  const qc = useQueryClient();
  const [token] = useState(() => takeJoinToken(loc as unknown as Location, window.history, sessionStore()));
  const [stage, setStage] = useState<Stage>(!token ? 'gone' : supported() ? 'checking' : 'unsupported');
  const [link, setLink] = useState<Link | null>(null);
  const [name, setName] = useState('');
  const [error, setError] = useState('');
  const device = deviceLabel(navigator.userAgent);

  useEffect(() => {
    if (!token || stage !== 'checking') return;
    let live = true;
    api<Link>('/api/join/check', json({ token })).then(
      (l) => { if (live) { setLink(l); setName(l.name); setStage('form'); } },
      (e: unknown) => {
        if (!live) return;
        const notHere = e instanceof ApiError && (e.body as { code?: unknown } | null)?.code === 'not_here';
        if (!notHere) forget();
        setStage(notHere ? 'not_here' : 'gone');
      },
    );
    return () => { live = false; };
  }, [token, stage]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!token || !link) return;
    setStage('joining');
    setError('');
    let joined: { slug: string; name: string };
    try {
      joined = await joinWithPasskey(token, link.again ? link.name : name.trim(), device);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) { forget(); setStage('gone'); return; }
      setError(err instanceof ApiError ? err.message : "That didn't finish. Try again.");
      setStage('form');
      return;
    }
    forget();
    try { await freshMe(qc); } catch { /* BookScope asks again */ }
    navigate(bookHref(joined.slug, '/'), { replace: true, state: { joined: joined.name } });
  }

  const frame = (heading: string, children: React.ReactNode) => (
    <main className="setup-page">
      <SetupFrame scene={<SetupScene light="warming" />} heading={heading} headingId="join-heading">{children}</SetupFrame>
    </main>
  );
  if (stage === 'checking') return frame('Steward', <div aria-busy="true" />);
  if (stage === 'gone') return frame('Steward', <Notice tone="error">{JOIN_GONE}</Notice>);
  if (stage === 'not_here') return frame('Steward', <Notice tone="error">{JOIN_NOT_HERE}</Notice>);
  if (stage === 'unsupported') return frame('Steward', <Notice tone="error">{JOIN_NO_PASSKEYS}</Notice>);
  const again = link?.again === true;
  return frame(again ? AGAIN_TITLE : joinTitle(link?.inviter ?? ''),
    <form onSubmit={submit}>
      {again
        ? <p><strong>{link?.name}</strong></p>
        : <>
            <p>{JOIN_LINE}</p>
            <Field label={YOUR_NAME}>
              <input autoComplete="name" value={name} maxLength={80} onChange={(e) => setName(e.target.value)} />
            </Field>
          </>}
      {error && <Notice tone="error">{error}</Notice>}
      <Button type="submit" className="btn--block" busy={stage === 'joining'} disabled={!again && !name.trim()}>{JOIN}</Button>
    </form>);
}

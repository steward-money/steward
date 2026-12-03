import { Fragment, useState, type FormEvent, type ReactNode } from 'react';
import { api, json } from '../../api/client';
import type { Role } from '../../api/types';
import { INVITE_AGAIN, INVITE_WITH_LINK, MANAGER_ROLE, ROLE, VIEWER_HINT, VIEWER_ROLE, YOUR_PASSWORD } from '../../lib/copy';
import { fieldError } from '../../lib/formErrors';
import { Button } from '../../ui/Button';
import { CopyButton } from '../../ui/CopyButton';
import { Field } from '../../ui/Field';
import { Notice } from '../../ui/Notice';
import { QrCode } from '../../ui/QrCode';
import { Sheet } from '../../ui/Sheet';
import * as J from './joinCopy';
import { failure } from './shared';

type Issued = { id: number; link: string; expires_at: string; name: string; role: Role; again: boolean };
type Stage = 'share' | 'who' | 'confirm' | 'link';

/** Words in `text` that are links: each key is a phrase, its value the address. Opens in a new tab (D22). */
function linked(text: string, links: Record<string, string>): ReactNode {
  const words = Object.keys(links);
  const pattern = new RegExp(`(${words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})`);
  return text.split(pattern).map((part, i) => (
    <Fragment key={i}>
      {part in links ? <a className="link" href={links[part]} target="_blank" rel="noopener noreferrer">{part}</a> : part}
    </Fragment>
  ));
}

/** Invite someone by a link and a QR code (project 5): share Steward in Tailscale, a name and a role, then the link.
 *  `again` is a lost phone: the manager's password, a confirm that says it can't be undone, then the link. `start`
 *  opens on the name and role (a new link for someone already invited). The link, token and all, lives in this sheet's
 *  state and nowhere else: no storage, no query cache. A lazy chunk. */
export function JoinSheet({ slug, address, again, start, onClose, onDone }: {
  slug: string; address: string; again?: { userId: number; name: string }; start?: { name: string; role: Role };
  onClose: () => void; onDone: (line: string) => void;
}) {
  const [stage, setStage] = useState<Stage>(again ? 'confirm' : start ? 'who' : 'share');
  const [name, setName] = useState(start?.name ?? '');
  const [role, setRole] = useState<Role>(start?.role ?? 'viewer');
  const [password, setPassword] = useState('');
  const [issued, setIssued] = useState<Issued | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [fieldMsg, setFieldMsg] = useState<string | undefined>();
  const base = `/api/books/${encodeURIComponent(slug)}`;

  async function make(e?: FormEvent) {
    e?.preventDefault();
    setBusy(true);
    setError('');
    setFieldMsg(undefined);
    try {
      const made = again
        ? await api<Issued>(`${base}/members/${again.userId}/join-link`, json({ current_password: password }))
        : await api<Issued>(`${base}/join-links`, json({ name: name.trim(), role }));
      setIssued(made);
      setPassword('');
      setStage('link');
    } catch (err) {
      const msg = fieldError(err, 'current_password');
      if (msg) setFieldMsg(msg);
      else setError(failure(err));
    }
    setBusy(false);
  }

  if (stage === 'share') {
    return (
      <Sheet open onClose={onClose} title={J.SHARE_FIRST}>
        <div className="sheet-form">
          <p>{linked(J.SHARE_LINE, { 'Share this device': J.SHARING_URL, Tailscale: J.TAILSCALE_URL })}</p>
          <ol>
            {J.shareSteps(J.deviceOf(address)).map((s) => <li key={s}>{linked(s, { 'admin console': J.ADMIN_URL })}</li>)}
          </ol>
          <Button onClick={() => setStage('who')}>{J.NEXT}</Button>
        </div>
      </Sheet>
    );
  }
  if (stage === 'who') {
    return (
      <Sheet open onClose={onClose} title={INVITE_WITH_LINK}>
        <form className="sheet-form" onSubmit={(e) => void make(e)}>
          <Field label={J.THEIR_NAME}><input maxLength={80} autoComplete="off" value={name} onChange={(e) => setName(e.target.value)} /></Field>
          <Field label={ROLE} hint={VIEWER_HINT}>
            <select value={role} onChange={(e) => setRole(e.target.value as Role)}>
              <option value="viewer">{VIEWER_ROLE}</option>
              <option value="manager">{MANAGER_ROLE}</option>
            </select>
          </Field>
          {error && <Notice tone="error">{error}</Notice>}
          <Button type="submit" busy={busy} disabled={!name.trim()}>{J.MAKE_LINK}</Button>
        </form>
      </Sheet>
    );
  }
  if (stage === 'confirm' && again) {
    return (
      <Sheet open onClose={onClose} title={J.inviteAgainTitle(again.name)}>
        <form className="sheet-form" onSubmit={(e) => void make(e)}>
          <p>{J.againBody(again.name)}</p>
          <Field label={YOUR_PASSWORD} error={fieldMsg}>
            <input type="password" autoComplete="current-password" value={password} onChange={(e) => { setPassword(e.target.value); setFieldMsg(undefined); }} />
          </Field>
          {error && <Notice tone="error">{error}</Notice>}
          <div className="member-actions">
            <Button type="submit" variant="danger" busy={busy} disabled={!password}>{INVITE_AGAIN}</Button>
            <Button variant="quiet" onClick={onClose}>{J.KEEP_AS_IS}</Button>
          </div>
        </form>
      </Sheet>
    );
  }
  if (!issued) return null;
  return (
    <Sheet open onClose={() => onDone(issued.again ? J.invitedAgain(issued.name) : J.linkMade(issued.name))} title={J.inviteName(issued.name)}>
      <div className="sheet-form">
        <p>{J.linkLine(issued.name)}</p>
        <QrCode text={issued.link} label={J.INVITE_QR} />
        <input readOnly aria-label={J.LINK_BOX} value={issued.link} onFocus={(e) => e.currentTarget.select()} />
        <div className="member-actions"><CopyButton text={issued.link} label={J.COPY_LINK} /></div>
        <p>{J.worksUntil(J.whenLabel(issued.expires_at))}</p>
        <p className="small muted">{J.NOT_OPENING}</p>
        <Button onClick={() => onDone(issued.again ? J.invitedAgain(issued.name) : J.linkMade(issued.name))}>{J.DONE}</Button>
      </div>
    </Sheet>
  );
}

export default JoinSheet;

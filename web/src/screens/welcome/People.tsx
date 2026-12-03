import { SetupWindowHelp } from '../../ui/SetupWindowHelp';
import { UserPlus } from 'lucide-react';
import { Suspense, useState } from 'react';
import { useMembers } from '../../api/hooks';
import type { JoinRow, Member, MemberList, Role } from '../../api/types';
import { useBook } from '../../book/BookContext';
import { INVITE_SOMEONE, MANAGER_ROLE, VIEWER_ROLE } from '../../lib/copy';
import { lazyScreen } from '../../lib/lazyScreen';
import { Acorn } from '../../ui/Acorn';
import { Button } from '../../ui/Button';
import { Card } from '../../ui/Card';
import { Shown } from '../../ui/Live';
import { Notice } from '../../ui/Notice';
import { openedByManager } from '../../ui/scene/steps';
import { Skeleton } from '../../ui/Skeleton';
import { momentAllowed } from '../../lib/momentAllowed';
import { OpenLink } from '../settings/OpenLink';
import type { WelcomeState } from './api';
import * as C from './copy';
import { useStepMoment } from './FirstRun';

// The invite sheet (sharing in Tailscale, a name, then the link and its code) is a lazy chunk, as Book members has it.
const JoinSheet = lazyScreen(() => import('../settings/JoinSheet'));

const roleWord = (r: Role) => (r === 'manager' ? MANAGER_ROLE : VIEWER_ROLE);
const isLink = (m: MemberList['members'][number]): m is JoinRow => 'join_id' in m;
const isPerson = (m: MemberList['members'][number]): m is Member => 'user_id' in m && m.user_id !== null;

/** The first run's people step (project 5): who is in the household and who has an open link, and a way to invite
 *  someone by a link and a QR code. Without phone access there is nothing to invite them to, so it says so. */
export function People({ state, go }: { state: WelcomeState; go: (to: 'money') => void }) {
  const book = useBook();
  const slug = book?.slug ?? 'ours';
  const members = useMembers(slug);
  const address = state.phone.address;
  const [sheet, setSheet] = useState<{ name: string; role: Role } | 'new' | null>(null);
  const [line, setLine] = useState('');
  const [error, setError] = useState('');
  const rows = members.data?.members ?? [];
  const people = rows.filter(isPerson);
  return (
    <section className="welcome__step" aria-labelledby="welcome-people-h">
      <h1 id="welcome-people-h" className="welcome__title">{C.WHO_TITLE}</h1>
      <p className="muted">{C.WHO_LINE}</p>
      {members.data && <Moment second={people.length >= 2} />}
      {line && <Notice>{line}</Notice>}
      {error && <Notice tone="error">{error}</Notice>}
      <Card className="lines">
        {members.isPending && <div className="line"><Skeleton lines={1} /></div>}
        {members.isError && <div className="line"><Notice tone="error">{members.error.message}</Notice></div>}
        {rows.map((m) => isLink(m) ? (
          <OpenLink key={`link-${m.join_id}`} slug={slug} row={m} canEdit={!!address} say={(l) => { setError(''); setLine(l); }} fail={setError}
            onNew={(r) => { setLine(''); setSheet({ name: r.display_name, role: r.role }); }} />
        ) : isPerson(m) ? (
          <div className="line" key={m.user_id}>
            <div className="line__main"><span>{m.display_name}</span></div>
            <span className="small muted">{roleWord(m.role)}</span>
          </div>
        ) : null)}
      </Card>
      {address ? (
        <Button variant="quiet" icon={UserPlus} onClick={() => { setLine(''); setSheet('new'); }}>{INVITE_SOMEONE}</Button>
      ) : (
        <p className="muted">
          <span>{C.PHONE_FIRST}</span>{' '}
          {openedByManager()
            ? <><span>{C.IN_SETUP_WINDOW}</span><SetupWindowHelp /></>
            : <a className="link" href={C.HOW_PHONE_URL} target="_blank" rel="noopener noreferrer">{C.HOW_PHONE}</a>}
        </p>
      )}
      <div className="welcome__foot">
        <button type="button" className="link" onClick={() => go('money')}>{C.SKIP_FOR_NOW}</button>
        <Button onClick={() => go('money')}>{C.NEXT}</Button>
      </div>
      {sheet && address && (
        <Suspense fallback={null}>
          <JoinSheet slug={slug} address={address} start={sheet === 'new' ? undefined : sheet} onClose={() => setSheet(null)}
            onDone={(l) => { setLine(l); setSheet(null); void members.refetch(); }} />
        </Suspense>
      )}
    </section>
  );
}

/** The acorn hops the first time a second person is in (spec 2.3). Mounted once the list is read, so a household that
 *  already had two people when the step opened is not cheered for it. */
function Moment({ second }: { second: boolean }) {
  const { ref, line } = useStepMoment(second, 'people');
  const allowed = momentAllowed('setupStep', { parent: false });
  return (
    <div className="welcome__headline">
      {allowed.face && <Acorn ref={ref} face={second ? 'win' : 'resting'} size={48} className="welcome__acorn" />}
      <Shown as="div" className="welcome__said">{line && <p data-testid="step-line">{line}</p>}</Shown>
    </div>
  );
}

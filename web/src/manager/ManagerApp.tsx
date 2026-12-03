import { useCallback, useEffect, useState } from 'react';
import { LiveRegions } from '../ui/Live';
import { SetupFrame } from '../ui/scene/SetupFrame';
import { SetupScene } from '../ui/scene/SetupScene';
import { ManagerError, managerFetch, onWindowClosed, setManagerToken, UPDATE_ENDED, type State, type UpdateProgress } from './api';
import * as C from './copy';
import { Ask } from './screens/Ask';
import { AskModel } from './screens/AskModel';
import { Backups } from './screens/Backups';
import { Closed } from './screens/Closed';
import { Installed } from './screens/Installed';
import { NoDocker } from './screens/NoDocker';
import { NoToken } from './screens/NoToken';
import { Overview } from './screens/Overview';
import { Phone } from './screens/Phone';
import { RestoreNew } from './screens/RestoreNew';
import { Refused } from './screens/Refused';
import { ResetPassword } from './screens/ResetPassword';
import { Starting } from './screens/Starting';
import { Updating } from './screens/Updating';
import { ThisComputer } from './screens/ThisComputer';
import { useKeepOpen } from './keepOpen';
import './manager.css';

// Mounted once the first load has succeeded: while the tab is visible it keeps the window from closing for want of use.
function KeepOpen() { useKeepOpen(); return null; }

type Load = { kind: 'loading' } | { kind: 'state'; state: State } | { kind: 'refused' };

// A fresh computer goes Overview, Starting, then This computer. A later paste that finds this window's own install opens
// on Installed, which can go to This computer, start it again or update it; an update found unfinished opens on Updating.
export function ManagerApp({ token }: { token: string | null }) {
  const [load, setLoad] = useState<Load>({ kind: 'loading' });
  const [starting, setStarting] = useState(false);
  const [onComputer, setOnComputer] = useState(false);
  const [updating, setUpdating] = useState(false);
  const [backups, setBackups] = useState(false);
  const [reset, setReset] = useState(false);
  const [restoring, setRestoring] = useState(false);     // Restore from a backup, opened from This computer
  // Phone access: in the first run, after This computer opened the account page; from Installed, asking to show the code or turn it off.
  const [phone, setPhone] = useState<{ first: boolean; accountHref: string | null; openOff: boolean } | null>(null);
  // Ask on this computer, opened from Installed: `openOff` opens on the question about turning it off.
  const [ask, setAsk] = useState<{ openOff: boolean } | null>(null);
  const [model, setModel] = useState(false);     // the local model screen, opened from Ask
  const [firstRun, setFirstRun] = useState(false);
  const [round, setRound] = useState(0);
  const [closed, setClosed] = useState(false);       // a request after the first load never reached the window
  const loaded = load.kind === 'state';
  useEffect(() => (loaded ? onWindowClosed(() => setClosed(true)) : undefined), [loaded]);
  useEffect(() => {
    setManagerToken(token);
    if (!token) return;
    let live = true;
    managerFetch<State>('/api/state').then(
      async (state) => {
        // An update cut off, or stuck, is where the window opens: it is not Installed's to leave alone.
        const unfinished = await managerFetch<UpdateProgress>('/api/update/progress').then(
          (p) => typeof p.phase === 'string' && (p.running || !UPDATE_ENDED.includes(p.phase)), () => false);
        if (!live) return;
        if (unfinished) setUpdating(true);
        setLoad({ kind: 'state', state });
      },
      (e) => { if (live && e instanceof ManagerError && e.status === 401) setLoad({ kind: 'refused' }); },
    );
    return () => { live = false; };
  }, [token, round]);
  // Start found something that isn't Steward's own: ask again, and the state names it.
  const refuse = useCallback(() => { setStarting(false); setRound((r) => r + 1); }, []);

  // The page's polite regions, in the page from the first paint and kept from screen to screen, for the lines a screen
  // says as they appear (Backups' restore line).
  const page = (children: React.ReactNode) => <LiveRegions><main className="manager-page">{loaded && <KeepOpen />}{children}</main></LiveRegions>;
  if (!token || load.kind === 'refused') return page(<NoToken />);
  if (closed) return page(<Closed />);
  if (load.kind === 'loading') {
    return page(<SetupFrame scene={<SetupScene light="dark" />} heading={C.LOADING} headingId="manager-heading"><div aria-busy="true" /></SetupFrame>);
  }
  const { state } = load;
  if (!state.docker) return page(<NoDocker />);
  if (state.existing.foreign.length > 0) return page(<Refused found={state.existing.foreign} adoptable={state.adoptable} blocked={state.adopt_blocked}
    onAdopted={() => setRound((r) => r + 1)} />);
  if (updating) return page(<Updating onClose={() => { setUpdating(false); setRound((r) => r + 1); }} />);
  if (backups) return page(<Backups onBack={() => setBackups(false)} />);
  if (reset) return page(<ResetPassword onBack={() => setReset(false)} />);
  if (phone) return page(<Phone first={phone.first} accountHref={phone.accountHref} openOff={phone.openOff}
    onClose={() => { setPhone(null); setRound((r) => r + 1); }} />);
  if (ask && model) return page(<AskModel onClose={() => setModel(false)} />);
  if (ask) return page(<Ask openOff={ask.openOff} onModel={() => setModel(true)} onClose={() => { setAsk(null); setModel(false); setRound((r) => r + 1); }} />);
  if (restoring) return page(<RestoreNew onClose={() => { setRestoring(false); setRound((r) => r + 1); }} />);
  if (onComputer) {
    return page(<ThisComputer onRestore={() => setRestoring(true)} onNext={firstRun ? (accountHref) => { setOnComputer(false); setFirstRun(false); setPhone({ first: true, accountHref, openOff: false }); } : undefined} />);
  }
  if (starting) return page(<Starting onDone={() => { setStarting(false); setOnComputer(true); }} onExisting={refuse} onChooseFolder={() => setBackups(true)} />);
  if (state.existing.own || state.adopted) {
    return page(<Installed running={state.running} tag={state.tag} ownTag={state.existing.own_tag} caps={state.caps ?? []} desktop={state.desktop ?? false} adopted={!state.existing.own} adoptedName={state.adopted?.name ?? null} phone={state.phone ?? null} ask={state.ask ?? null}
      onCheck={() => setOnComputer(true)} onStart={() => setStarting(true)} onUpdate={() => setUpdating(true)} onBackups={() => setBackups(true)} onReset={() => setReset(true)} onRestore={() => setRestoring(true)}
      onPhone={(openOff) => setPhone({ first: false, accountHref: null, openOff })} onAsk={(openOff) => setAsk({ openOff })} />);
  }
  return page(<Overview downloadBytes={state.download_bytes} onStarted={() => { setFirstRun(true); setStarting(true); }} />);
}

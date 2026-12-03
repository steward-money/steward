import { useEffect, useRef, useState } from 'react';
import { Button } from '../../ui/Button';
import { DrawnCheck } from '../../ui/scene/DrawnCheck';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { useChange } from '../busy';
import { managerFetch, type CheckStatus, type ModelProgress } from '../api';
import * as C from '../copy';
import { Linked } from './Ask';

const POLL_MS = 2000;
type Which = 'sorting' | 'scans';
type Where = 'docker' | 'app';
type App = { answering: boolean; version: string | null };

/** A local model: where it runs (Docker on an NVIDIA card, or Ollama's own app), the two fixed models downloaded with
 *  progress that can stop, and the way back. The window follows /api/ask/model, every two seconds while a download runs. */
export function AskModel({ pollMs = POLL_MS, onClose }: { pollMs?: number; onClose: () => void }) {
  const [model, setModel] = useState<ModelProgress | null>(null);
  const [card, setCard] = useState<string | null>(null);
  const [app, setApp] = useState<App | null>(null);
  const [busy, setBusy] = useState(false);
  const { change: post, busyLine } = useChange();
  const [checking, setChecking] = useState(false);
  const [stoppedUsing, setStoppedUsing] = useState(false);
  const lastWhere = useRef<Where | null>(null);
  if (model?.where) lastWhere.current = model.where;

  const look = () => managerFetch<ModelProgress>('/api/ask/model').then(setModel, () => { /* the next look tries again */ });
  const pulling = model?.pull?.state === 'pulling';
  // A change of where runs on the manager (Ollama's image to download, a start): the manager says so from the answer to
  // its POST until it has happened or failed, and the screen follows it, with its line and no button to press again.
  const change = model?.changing ?? null;
  const moving = change !== null;
  const following = pulling || moving;
  useEffect(() => {
    let live = true;
    const ask = () => { managerFetch<ModelProgress>('/api/ask/model').then((m) => { if (live) setModel(m); }, () => { /* the next poll tries again */ }); };
    ask();
    if (!following) return () => { live = false; };
    const id = window.setInterval(ask, pollMs);
    return () => { live = false; window.clearInterval(id); };
  }, [following, pollMs]);
  useEffect(() => {
    let live = true;
    managerFetch<CheckStatus>('/api/machine-check').then((c) => { if (live) setCard(c.data?.facts?.gpu?.name ?? null); }, () => { /* the card's name is only a label */ });
    return () => { live = false; };
  }, []);

  /** A write that moves the model along; the screen then looks again. */
  async function send(path: string, body?: unknown) {
    setBusy(true);
    try {
      await post(path, { method: 'POST', ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
      setModel((m) => m && { ...m, error: null });          // the manager forgot how the last one failed when this started
    } catch { /* the look below shows where it stands, and the button is there to press again */ }
    await look();
    setBusy(false);
  }
  const choose = (where: Where | null) => {
    setStoppedUsing(where === null);
    return send('/api/ask/model/where', { where });
  };
  async function checkApp() {
    setChecking(true);
    try { setApp(await managerFetch<App>('/api/ask/model/app-check', { method: 'POST' })); }
    catch { setApp({ answering: false, version: null }); }
    setChecking(false);
  }

  const where = model?.where ?? null;
  const choices = model?.choices;
  const showDocker = choices?.docker && (where === null || where === 'docker');
  const showApp = choices?.app && (where === null || where === 'app');
  const none = model && !choices?.docker && !choices?.app;
  const keptLine = stoppedUsing && where === null && lastWhere.current !== null;

  const modelLine = (which: Which) => {
    if (!model) return null;
    const ready = model.have[which];
    const pull = model.pull?.which === which ? model.pull : null;
    const gb = which === 'sorting' ? '6.6' : '7.2';
    if (ready) return <li key={which}><span className="manager-mark"><DrawnCheck drawn /></span>{which === 'sorting' ? C.SORTING_READY : C.SCANS_READY}</li>;
    if (pull?.state === 'pulling') {
      const known = pull.done_bytes !== null && pull.total_bytes !== null && pull.total_bytes > 0;
      return (
        <li key={which} className="manager-pull">
          <span className="manager-mark">
            <DrawnCheck drawn={false} />
            {!known && <span className="manager-dots" aria-hidden="true"><i /><i /><i /></span>}
          </span>
          <span>
            {C.DOWNLOADING_MODEL}
            {known && <> <progress value={pull.done_bytes ?? 0} max={pull.total_bytes ?? 1} aria-label={C.DOWNLOADING_MODEL} /> {`${((pull.done_bytes ?? 0) / 1e9).toFixed(1)} of ${C.sizeLabel(pull.total_bytes ?? 0)}`}</>}
          </span>
        </li>
      );
    }
    if (which === 'scans' && where === 'docker' && !choices?.scans) return <li key={which}><span className="manager-muted">{C.SCANS_NEED}</span></li>;
    return (
      <li key={which}>
        {pull?.state === 'stopped' && <p>{C.DOWNLOAD_STOPPED}</p>}
        <Button variant="quiet" busy={busy} disabled={pulling || moving} onClick={() => void send('/api/ask/model/pull', { which })}>
          {which === 'sorting' ? C.getSorting(gb) : C.getScans(gb)}
        </Button>
      </li>
    );
  };

  // The change of where going on the manager: Ollama's image download in Docker (a bar once Docker says its size), then
  // the start; breathing dots while there are no numbers.
  const changeLine = () => {
    if (!change) return null;
    const downloading = change.stage === 'downloading';
    const known = downloading && change.done_bytes !== null && change.total_bytes !== null && change.total_bytes > 0;
    const text = downloading ? (known ? C.ollamaDownloading(change.done_bytes ?? 0, change.total_bytes ?? 0) : C.OLLAMA_DOWNLOADING)
      : change.where === 'docker' ? C.OLLAMA_STARTING : change.where === 'app' ? C.APP_CONNECTING : C.MODEL_STOPPING;
    return (
      <ul className="manager-lines">
        <li className="manager-pull">
          <span className="manager-mark">
            <DrawnCheck drawn={false} />
            {!known && <span className="manager-dots" aria-hidden="true"><i /><i /><i /></span>}
          </span>
          <span>
            {text}
            {known && <> <progress value={change.done_bytes ?? 0} max={change.total_bytes ?? 1} aria-label={C.OLLAMA_DOWNLOADING} /></>}
          </span>
        </li>
      </ul>
    );
  };

  return (
    <SetupFrame scene={<SetupScene light="lit" smoke />} caption={C.HERE} heading={C.MODEL} headingId="manager-heading">
      {model === null && <div aria-busy="true" />}
      {model && <p>{C.MODEL_LEAD}</p>}
      {busyLine}
      {model?.error && <p role="alert" className="manager-error">{C.MODEL_ERRORS[model.error]}</p>}
      {showDocker && (
        <div className="manager-card">
          <h2 className="manager-sub">{C.inDocker(card ?? '')}</h2>
          <p>{C.IN_DOCKER_LINE}</p>
          {where === null && !keptLine && <div className="manager-actions"><Button busy={busy} disabled={moving} onClick={() => void choose('docker')}>{C.USE_CARD}</Button></div>}
        </div>
      )}
      {showApp && (
        <div className="manager-card">
          <h2 className="manager-sub"><Linked line={C.IN_APP} word="Ollama" href={C.OLLAMA_URL} /></h2>
          <p>{C.D13}</p>
          {where === null && !keptLine && (
            <>
              {app?.answering ? <p>{C.ollamaFound(app.version ?? '')}</p> : app ? <p>{C.NO_OLLAMA}</p> : null}
              <div className="manager-actions">
                <Button variant={app?.answering ? 'quiet' : 'primary'} busy={checking} disabled={moving} onClick={() => void checkApp()}>{C.CHECK_OLLAMA}</Button>
                {app?.answering && <Button busy={busy} disabled={moving} onClick={() => void choose('app')}>{C.USE_OLLAMA}</Button>}
              </div>
            </>
          )}
        </div>
      )}
      {none && (
        <>
          <p>{C.NEEDS_CARD}</p>
          <p className="manager-muted"><Linked line={C.GPU_GUIDE_LINE} word="by hand" href={C.GPU_GUIDE} /></p>
        </>
      )}
      {keptLine && (
        <>
          <p>{C.STOPPED_USING}</p>
          <div className="manager-actions"><Button busy={busy} disabled={moving} onClick={() => void choose(lastWhere.current)}>{C.USE_AGAIN}</Button></div>
        </>
      )}
      {changeLine()}
      {where !== null && model && (
        <ul className="manager-lines">
          {modelLine('sorting')}
          {modelLine('scans')}
        </ul>
      )}
      <div className="manager-actions">
        {pulling && <Button variant="quiet" busy={busy} onClick={() => void send('/api/ask/model/cancel')}>{C.STOP_DOWNLOAD}</Button>}
        {where !== null && <Button variant="quiet" busy={busy} disabled={moving} onClick={() => void choose(null)}>{C.STOP_USING}</Button>}
        <Button variant="quiet" onClick={onClose}>{C.BACK}</Button>
      </div>
    </SetupFrame>
  );
}

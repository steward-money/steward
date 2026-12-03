import { HOW_TO_OPEN, OPEN_CLOSES, OPEN_GUIDE, OPEN_GUIDE_LINK, OPEN_HEAD, OPEN_STEPS, OPEN_WHERE } from './setupWindowCopy';

function Steps() {
  return (
    <>
      <p>{OPEN_WHERE}</p>
      <ol>{OPEN_STEPS.map((s) => <li key={s}>{s}</li>)}</ol>
      <p>{OPEN_CLOSES} <a className="link" href={OPEN_GUIDE} target="_blank" rel="noopener noreferrer">{OPEN_GUIDE_LINK}</a></p>
    </>
  );
}

/** How to open the setup window, beside any sentence that names it: folded under "How to open it", or with `open`
 *  (Settings) the steps shown at once under their heading. Nothing to ask the server and nothing to remember. */
export function SetupWindowHelp({ open = false }: { open?: boolean }) {
  if (open) return <section className="setup-window-help"><h2>{OPEN_HEAD}</h2><Steps /></section>;
  return <details className="setup-window-help small"><summary>{HOW_TO_OPEN}</summary><Steps /></details>;
}

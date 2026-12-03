import { useRef, useState, type ReactNode } from 'react';
import { Button } from '../../ui/Button';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { useChange } from '../busy';
import * as C from '../copy';

// The mockup's icons, one path set each.
const ICONS: ReactNode[] = [
  <path key="d" d="M12 4v11M7 10l5 5 5-5M5 20h14" />,
  <g key="c"><path d="M4 16a8 8 0 0 1 16 0" /><path d="M12 16l4-5" /></g>,
  <g key="a"><circle cx="12" cy="8" r="4" /><path d="M4 20c1.5-4 4.5-6 8-6s6.5 2 8 6" /></g>,
  <g key="k"><circle cx="8" cy="12" r="4" /><path d="M12 12h9M18 12v3M21 12v2" /></g>,
  <g key="p"><rect x="7" y="3" width="10" height="18" rx="2" /><path d="M11 18h2" /></g>,
  <g key="l"><path d="M3 11l9-7 9 7" /><path d="M5 10v10h14V10" /></g>,
];

export function Overview({ downloadBytes, onStarted }: { downloadBytes: number | null; onStarted: () => void }) {
  const [busy, setBusy] = useState(false);
  const { change, busyLine } = useChange();
  const sent = useRef(false);
  const steps: [string, string | null][] = [
    [C.STEP_DOWNLOAD, downloadBytes === null ? null : C.sizeLabel(downloadBytes)],
    [C.STEP_CHECK, null], [C.STEP_ACCOUNT, null], [C.STEP_KEY, null],
    [C.STEP_PHONE, C.PILL_PHONE], [C.STEP_LOOK, C.PILL_LOOK],
  ];

  async function start() {
    if (sent.current) return;
    sent.current = true;
    setBusy(true);
    try {
      await change('/api/start', { method: 'POST' });
      onStarted();
    } catch {
      sent.current = false;       // the post didn't land: Start can be pressed again
      setBusy(false);
    }
  }

  return (
    <SetupFrame scene={<SetupScene light="dark" />} caption={C.BEFORE} heading={C.OVERVIEW} headingId="manager-heading">
      <p className="manager-lead">{C.ABOUT}</p>
      <div className="manager-tl">
        <span className="manager-tl__fill" aria-hidden="true" />
        <ol className="manager-tl__list">
          {steps.map(([name, pill], i) => (
            <li key={name}>
              <span className="manager-tl__icon" aria-hidden="true">
                <svg viewBox="0 0 24 24" focusable="false">{ICONS[i]}</svg>
              </span>
              <b>{name}</b>
              {pill !== null && <span className="manager-tl__pill">{pill}</span>}
            </li>
          ))}
        </ol>
      </div>
      <p className="manager-small">{C.SMALL_BEFORE}<a href={C.TAILSCALE_HREF} target="_blank" rel="noopener noreferrer">{C.TAILSCALE}</a>{C.SMALL_AFTER}</p>
      {busyLine}
      <Button busy={busy} onClick={() => void start()}>{C.START}</Button>
    </SetupFrame>
  );
}

import { Meter } from '../Meter';
import { SetupScene } from '../scene/SetupScene';
import { LEVEL, rowProblem, type Facts, type MachineCheckData, type PaceRow } from './contract';
import { DESKTOP, diskLine, ESTIMATE, gpuLine, LAPTOP, memoryLine, NOT_MEASURED, ROW_NOT_MEASURED, TIMED, WORDS } from './copy';
import './machineCheck.css';

/** One decimal with a trailing .0 dropped: 7.8, 16. */
const gb = (n: number) => n.toFixed(1).replace(/\.0$/, '');

function FactLines({ facts }: { facts: Facts }) {
  return (
    <div className="mc__facts">
      <p>{memoryLine(gb(facts.memory_gb), facts.cpus)}</p>
      {facts.disk_free_gb !== null && <p>{diskLine(gb(facts.disk_free_gb))}</p>}
      {facts.laptop !== null && <p>{facts.laptop ? LAPTOP : DESKTOP}</p>}
      {facts.gpu && <p>{gpuLine(facts.gpu.name, gb(facts.gpu.memory_gb))}</p>}
    </div>
  );
}

function Row({ row }: { row: PaceRow }) {
  const { pace } = row;
  const feature = <b className="mc__feature">{row.feature}</b>;
  if (rowProblem(row)) return <li className="mc__row">{feature}<span className="mc__note">{ROW_NOT_MEASURED}</span></li>;
  if (pace === 'cannot') return <li className="mc__row">{feature}<span className="mc__cannot">{row.needs_text}</span></li>;
  if (pace === 'later') return <li className="mc__row">{feature}<Meter level={0} /><span className="mc__later">{WORDS.later}</span></li>;
  const estimate = row.basis?.kind === 'estimate';
  const number = [row.number_text, estimate ? ESTIMATE : ''].filter(Boolean).join(' · ');
  return (
    <li className="mc__row">
      {feature}
      <Meter level={LEVEL[pace]} />
      <span className="mc__word">{WORDS[pace]}</span>
      {number && <span className="mc__number">{number}</span>}
    </li>
  );
}

/** How each job runs on this computer: a meter and a calm word, never a grade. A pace shows only with a basis behind it. */
export function MachineCheck({ data, scene = true }: { data: MachineCheckData; scene?: boolean }) {
  return (
    <div className="mc">
      {scene && <div className="mc__scene"><SetupScene light="lit" /></div>}
      <p className="mc__line">{data.state === 'measured' ? TIMED : NOT_MEASURED}</p>
      {data.rows.length > 0 && <ul className="mc__rows">{data.rows.map((r, i) => <Row key={`${r.feature}-${i}`} row={r} />)}</ul>}
      {data.facts && <FactLines facts={data.facts} />}
    </div>
  );
}

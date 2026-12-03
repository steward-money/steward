import { useState } from 'react';
import { Button } from '../../ui/Button';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { isHeldBack, type Found, type State } from '../api';
import { useChange } from '../busy';
import * as C from '../copy';

// Something of Steward's that this window didn't make. It starts nothing beside it. When exactly one install can be
// managed as it is (adoptable), the window offers to; Leave it alone goes back to how to open it. Why none is offered,
// when it is not, is said in place of the offer.
export function Refused({ found, adoptable = null, blocked = null, onAdopted }: {
  found: Found[]; adoptable?: State['adoptable']; blocked?: State['adopt_blocked']; onAdopted: () => void;
}) {
  const [left, setLeft] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const { change, busyLine } = useChange();
  const offer = adoptable && !left;

  async function adopt(name: string) {
    setBusy(true);
    setFailed(false);
    try { await change('/api/adopt', { method: 'POST', body: JSON.stringify({ name }) }); onAdopted(); }
    catch (e) { setFailed(!isHeldBack(e)); }
    setBusy(false);
  }

  return (
    <SetupFrame scene={<SetupScene light="warming" />} heading={C.REFUSED} headingId="manager-heading">
      <p>{C.REFUSED_LINE}</p>
      <ul className="manager-found">
        {found.map((f) => <li key={`${f.kind}:${f.name}`}>{f.name}</li>)}
      </ul>
      {offer && (
        <>
          <p>{C.ADOPT_LINE}</p>
          <p className="manager-muted">{C.dataAt(adoptable.data_shown)}</p>
          {busyLine}
          {failed && <p role="alert" className="manager-error">{C.ADOPT_FAILED}</p>}
          <div className="manager-actions">
            <Button busy={busy} onClick={() => void adopt(adoptable.name)}>{C.ADOPT}</Button>
            <Button variant="quiet" onClick={() => setLeft(true)}>{C.LEAVE}</Button>
          </div>
        </>
      )}
      {!offer && blocked === 'none_running' && <p>{C.ADOPT_NONE_RUNNING}</p>}
      {!offer && blocked === 'several' && <p>{C.ADOPT_SEVERAL}</p>}
      {!offer && blocked !== 'none_running' && blocked !== 'several' && <p>{C.REFUSED_OPEN}</p>}
    </SetupFrame>
  );
}

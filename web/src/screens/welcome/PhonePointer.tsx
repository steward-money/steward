import { useQueryClient } from '@tanstack/react-query';
import { useEffect } from 'react';
import { Button } from '../../ui/Button';
import { SetupWindowHelp } from '../../ui/SetupWindowHelp';
import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import { stepCaption } from '../../ui/scene/steps';
import type { WelcomeState } from './api';
import * as C from './copy';

/** The first run's phone step when the setup window opened Steward: phone access is turned on there, not here. This says
 *  where it stands, and the welcome asks again whenever this tab is looked at, so the address shows once it is on. */
export function PhonePointer({ state, onNext }: { state: WelcomeState; onNext: () => void }) {
  const qc = useQueryClient();
  useEffect(() => {
    const again = () => { void qc.invalidateQueries({ queryKey: ['welcome'] }); };
    window.addEventListener('focus', again);
    return () => window.removeEventListener('focus', again);
  }, [qc]);
  const address = state.phone.address;
  return (
    <SetupFrame scene={<SetupScene light="lit" path={address !== null} />} caption={`${stepCaption(5)} · Optional`} heading={C.PHONE} headingId="welcome-phone-h">
      <p>{address ? C.phoneAt(address) : C.POINTER_LINE}</p>
      {address === null && <SetupWindowHelp />}
      <div className="welcome__foot">
        {address === null && <button type="button" className="link" onClick={onNext}>{C.SKIP_FOR_NOW}</button>}
        <Button onClick={onNext}>{C.NEXT}</Button>
      </div>
    </SetupFrame>
  );
}

import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import * as C from '../copy';
import { ReopenSteps } from './NoToken';

export function Closed() {
  return (
    <SetupFrame scene={<SetupScene light="dark" />} heading={C.CLOSED} headingId="manager-heading">
      <p>{C.CLOSED_LINE}</p>
      <ReopenSteps />
    </SetupFrame>
  );
}

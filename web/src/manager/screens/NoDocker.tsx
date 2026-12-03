import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import * as C from '../copy';

export function NoDocker() {
  return (
    <SetupFrame scene={<SetupScene light="dark" />} heading={C.NO_DOCKER} headingId="manager-heading">
      <p>
        {C.NO_DOCKER_LINE_BEFORE}
        <a href={C.NO_DOCKER_LINK_HREF} target="_blank" rel="noopener noreferrer">{C.NO_DOCKER_LINK}</a>
        {C.NO_DOCKER_LINE_AFTER}
      </p>
    </SetupFrame>
  );
}

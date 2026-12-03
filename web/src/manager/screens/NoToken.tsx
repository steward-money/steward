import { SetupFrame } from '../../ui/scene/SetupFrame';
import { SetupScene } from '../../ui/scene/SetupScene';
import * as C from '../copy';

/** How to open the window again: from Docker Desktop first, the terminal only as an aside. */
export function ReopenSteps() {
  return (
    <>
      <ol>
        {C.REOPEN_STEPS.map((step, i) => (
          <li key={step}>
            {i === 0
              ? <>{step.slice(0, step.indexOf(C.NO_DOCKER_LINK))}<a href={C.NO_DOCKER_LINK_HREF} target="_blank" rel="noopener noreferrer">{C.NO_DOCKER_LINK}</a>{step.slice(step.indexOf(C.NO_DOCKER_LINK) + C.NO_DOCKER_LINK.length)}</>
              : step}
          </li>
        ))}
      </ol>
      <p className="manager-muted">{C.REOPEN_WHY}</p>
      <p className="manager-muted">{C.REOPEN_TERMINAL}</p>
      <p className="manager-muted">
        {C.REOPEN_GONE_BEFORE}<a href={C.RELEASES} target="_blank" rel="noopener noreferrer">{C.REOPEN_GONE_LINK}</a>{C.REOPEN_GONE_AFTER}
      </p>
    </>
  );
}

export function NoToken() {
  return (
    <SetupFrame scene={<SetupScene light="dark" />} heading={C.NO_TOKEN} headingId="manager-heading">
      <ReopenSteps />
    </SetupFrame>
  );
}

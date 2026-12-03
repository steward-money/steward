import type { ReactNode } from 'react';
import './frame.css';

// The setup's card: the scene across its top, an optional caption, the heading, then the screen's own content.
export function SetupFrame({ scene, caption, heading, headingId, children }: {
  scene: ReactNode; caption?: string; heading: string; headingId: string; children: ReactNode;
}) {
  return (
    <section className="setup-frame" aria-labelledby={headingId}>
      <div className="setup-frame__scene">{scene}</div>
      <div className="setup-frame__body">
        {caption && <p className="setup-frame__cap">{caption}</p>}
        <h1 id={headingId} className="setup-frame__h">{heading}</h1>
        {children}
      </div>
    </section>
  );
}

import { useId, type Ref } from 'react';
import { Acorn } from '../Acorn';
import './scene.css';

export type Light = 'dark' | 'warming' | 'lit';

// The setup's landscape: the mockup's simplified ground and house, painted with the --scene-* tokens so it follows the sky.
// `smoke` is Ask being on: three puffs above the chimney, which rise under no-preference and are drawn still otherwise.
export function SetupScene({ light, path = false, acorn = false, acornRef, smoke = false }: {
  light: Light; path?: boolean; acorn?: boolean; acornRef?: Ref<SVGSVGElement>; smoke?: boolean;
}) {
  const sky = `scene-sky-${useId().replace(/:/g, '')}`;
  return (
    <svg className="scene" viewBox="0 0 400 110" preserveAspectRatio="xMidYMax slice" aria-hidden="true" focusable="false">
      <defs>
        <linearGradient id={sky} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="var(--scene-sky-top)" />
          <stop offset=".7" stopColor="var(--scene-sky-mid)" />
        </linearGradient>
      </defs>
      <rect width="400" height="110" fill={`url(#${sky})`} />
      <circle cx="300" cy="26" r="15" fill="var(--scene-sun)" />
      <path d="M0 64 C80 46 150 58 220 50 S350 38 400 52 V110 H0Z" fill="var(--scene-hill-far)" />
      <path d="M0 82 C90 66 170 78 240 72 S360 64 400 74 V110 H0Z" fill="var(--scene-hill-near)" />
      <path d="M0 97 C110 87 200 95 280 91 S370 87 400 91 V110 H0Z" fill="var(--scene-hill-front)" />
      <ellipse cx="300" cy="101" rx="48" ry="6" fill="var(--scene-water)" />
      <g transform="translate(330,36)">
        <rect x="8" y="30" width="6" height="28" fill="var(--scene-trunk)" />
        <circle cx="11" cy="24" r="18" fill="var(--scene-crown)" />
        <circle cx="1" cy="30" r="11" fill="var(--scene-crown-2)" />
        <circle cx="22" cy="30" r="11" fill="var(--scene-crown-2)" />
      </g>
      {path && <path className="scene__path" d="M128 92 C170 96 220 98 262 100" stroke="var(--scene-path)" strokeWidth="5" fill="none" strokeLinecap="round" />}
      <g transform="translate(96,46)">
        <rect x="0" y="16" width="40" height="30" fill="var(--scene-house)" />
        <rect className="scene__chimney" x="30" y="2" width="6" height="11" fill="var(--scene-door)" />
        <path d="M-4 18 L20 0 L44 18Z" fill="var(--scene-roof)" />
        {smoke && (
          <g className="scene__smoke">
            <circle className="scene__puff" cx="33" cy="-3" r="3" />
            <circle className="scene__puff" cx="36" cy="-10" r="4" />
            <circle className="scene__puff" cx="32" cy="-18" r="5" />
          </g>
        )}
        <rect x="25" y="30" width="8" height="16" fill="var(--scene-door)" />
        <circle className="scene__glow" data-light={light} cx="10" cy="28" r="9" />
        <rect className="scene__window" data-light={light} x="6" y="24" width="8" height="8" />
      </g>
      {acorn && <g transform="translate(150,78)"><Acorn ref={acornRef} face="win" size={14} season={null} /></g>}
    </svg>
  );
}

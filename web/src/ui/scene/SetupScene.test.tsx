import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { DrawnCheck } from './DrawnCheck';
import { SetupFrame } from './SetupFrame';
import { SetupScene, type Light } from './SetupScene';

const svgOf = (c: HTMLElement) => c.querySelector<SVGSVGElement>('svg.scene')!;

describe('the setup scene', () => {
  it('is decoration: hidden from screen readers, with no text', () => {
    const svg = svgOf(render(<SetupScene light="dark" />).container);
    expect(svg).toHaveAttribute('aria-hidden', 'true');
    expect(svg).toHaveAttribute('viewBox', '0 0 400 110');
    expect(svg.textContent).toBe('');
  });

  it('draws the path and the acorn only when asked', () => {
    const plain = render(<SetupScene light="lit" />).container;
    expect(plain.querySelector('.scene__path')).toBeNull();
    expect(plain.querySelector('svg.acorn')).toBeNull();
    const full = render(<SetupScene light="lit" path acorn />).container;
    expect(full.querySelector('.scene__path')).not.toBeNull();
    expect(full.querySelector('svg.acorn')).toHaveAttribute('data-face', 'win');
  });

  it('draws a chimney always and smoke only when asked', () => {
    const plain = render(<SetupScene light="lit" />).container;
    expect(plain.querySelector('.scene__chimney')).not.toBeNull();
    expect(plain.querySelector('.scene__smoke')).toBeNull();
    const smoking = render(<SetupScene light="lit" smoke />).container;
    expect(smoking.querySelector('.scene__chimney')).not.toBeNull();
    expect(smoking.querySelectorAll('.scene__puff')).toHaveLength(3);
    expect(smoking.querySelector('svg.scene')).toHaveAttribute('aria-hidden', 'true');
  });

  it.each(['dark', 'warming', 'lit'] as const)('marks the window %s', (light: Light) => {
    const { container } = render(<SetupScene light={light} />);
    expect(container.querySelector('.scene__window')).toHaveAttribute('data-light', light);
  });
});

describe('the drawn check', () => {
  it.each([true, false])('reports drawn=%s on its path', (drawn) => {
    const { container } = render(<DrawnCheck drawn={drawn} />);
    expect(container.querySelector('path')).toHaveAttribute('d', 'M3 8.5l3.2 3L13 4.5');
    expect(container.querySelector('path')).toHaveAttribute('data-drawn', String(drawn));
  });
});

describe('the setup frame', () => {
  it('names the card by its heading and shows the caption only when given', () => {
    const { container, rerender } = render(<SetupFrame scene={<i />} heading="Steward is home" headingId="h">body</SetupFrame>);
    expect(container.querySelector('h1#h')).toHaveTextContent('Steward is home');
    expect(container.querySelector('.setup-frame__cap')).toBeNull();
    rerender(<SetupFrame scene={<i />} caption="Step 1" heading="Steward is home" headingId="h">body</SetupFrame>);
    expect(container.querySelector('.setup-frame__cap')).toHaveTextContent('Step 1');
  });
});

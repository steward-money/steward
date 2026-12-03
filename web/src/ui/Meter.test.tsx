import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Meter, passwordLevel, type MeterLevel } from './Meter';

describe('Meter', () => {
  it.each([[0, 0], [1, 1], [2, 2], [3, 3], [4, 4]] as [MeterLevel, number][])(
    'level %i fills %i segments, hidden from screen readers', (level, filled) => {
      const { container } = render(<Meter level={level} />);
      const meter = container.firstElementChild as HTMLElement;
      expect(meter).toHaveClass('pace-meter', `pace-meter--l${level}`);
      expect(meter).toHaveAttribute('aria-hidden', 'true');
      expect(meter.querySelectorAll('i')).toHaveLength(4);
      expect(meter.querySelectorAll('i.on')).toHaveLength(filled);
    });
});

describe('passwordLevel', () => {
  it.each([
    ['a'.repeat(11), false, 0], ['a'.repeat(12), false, 1], ['a'.repeat(16), false, 2], ['a'.repeat(20), false, 3],
    ['a'.repeat(28), false, 4], ['a'.repeat(40), true, 0], ['Aa1!Aa1!Aa1!', false, 1],
  ] as [string, boolean, MeterLevel][])('passwordLevel(%s, %s) is %i', (pw, common, level) => {
    expect(passwordLevel(pw, common)).toBe(level);
  });

  it('counts a password not yet checked by length alone', () => {
    expect(passwordLevel('a'.repeat(16), null)).toBe(2);
  });
});

import { describe, expect, it } from 'vitest';
import { restoreLabel, when } from './restoreLabel';

describe('restoreLabel', () => {
  it.each([
    ['2026-11-20T03:00', '2026-11-20T09:00', "Restore last night's copy"],
    ['2026-11-19T22:30', '2026-11-20T07:00', "Restore last night's copy"],
    ['2026-11-18T03:00', '2026-11-20T09:00', 'Restore the copy from Wednesday at 3:00'],
    ['2026-11-01T03:00', '2026-11-20T09:00', 'Restore the copy from November 1 at 3:00'],
    ['2026-11-19T17:59', '2026-11-20T07:00', 'Restore the copy from Thursday at 17:59'],
    ['2026-11-20T06:00', '2026-11-20T09:00', 'Restore the copy from Friday at 6:00'],
  ])('%s seen at %s', (made, now, label) => {
    expect(restoreLabel(new Date(made), new Date(now))).toBe(label);
  });

  it('gives the same words without the verb for the lines below', () => {
    const now = new Date('2026-11-20T09:00');
    expect(when(new Date('2026-11-20T03:00'), now)).toBe('last night');
    expect(when(new Date('2026-11-18T03:05'), now)).toBe('Wednesday at 3:05');
    expect(when(new Date('2026-11-01T03:00'), now)).toBe('November 1 at 3:00');
  });

  it('shows the date, not the weekday, from the seventh day back', () => {
    const now = new Date('2026-11-20T09:00');
    expect(when(new Date('2026-11-14T12:00'), now)).toBe('Saturday at 12:00');
    expect(when(new Date('2026-11-13T12:00'), now)).toBe('November 13 at 12:00');
  });
});

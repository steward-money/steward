import { screen } from '@testing-library/react';
import { lazy } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { wrapBook } from '../../test-utils';
import { HOME, homeWith } from './fixtures';
import { Verdict } from './Verdict';

// The payday part never arrives here (test-setup preloads every lazy part, so the real one would be in at once).
vi.mock('./lazyMoments', () => ({ PaydayMoment: lazy(() => new Promise<never>(() => {})) }));

describe("the payday line's room (#24)", () => {
  it('holds the line\'s place while its part loads, as tall as the line (home.css) and hidden from a screen reader', () => {
    const came = homeWith({ flow: { ...HOME.flow, net_cents: 90_000, payday: null, payday_came: { day: 1 } } });
    wrapBook(<Verdict data={came} ready />);
    const room = screen.getByTestId('payday-room');
    expect(room).toHaveAttribute('aria-hidden', 'true');
    expect(room).toHaveClass('verdict__payday', 'verdict__payday-room');
    expect(screen.queryByTestId('payday-came')).toBeNull();
  });
});

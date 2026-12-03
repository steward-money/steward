import { render, screen } from '@testing-library/react';
import fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import { MachineCheck } from './MachineCheck';
import { ESTIMATE, ROW_NOT_MEASURED, WORDS } from './copy';

const PACES = ['swift', 'brisk', 'steady', 'unhurried', 'later', 'cannot'] as const;
const FOUR = ['swift', 'brisk', 'steady', 'unhurried'] as const;
type Four = (typeof FOUR)[number];
const isFour = (p: string): p is Four => (FOUR as readonly string[]).includes(p);

const row = fc.record({
  feature: fc.stringMatching(/^F-[A-Za-z]{1,12}$/),
  pace: fc.constantFrom(...PACES),
  number_text: fc.string({ maxLength: 30 }),
  needs_text: fc.option(fc.stringMatching(/^Needs [a-z ]{1,20}$/), { nil: undefined }),
  basis: fc.option(fc.oneof(
    fc.constant({ kind: 'estimate' as const }),
    fc.record({ kind: fc.constant('measured' as const), at: fc.constant('2026-11-22T10:00:00Z') }),
  ), { nil: undefined }),
});

describe('MachineCheck, any rows', () => {
  it('every pace shown is backed by a measurement or marked as an estimate', () => {
    fc.assert(fc.property(fc.array(row, { maxLength: 8 }), (rows) => {
      const { unmount } = render(<MachineCheck data={{ state: 'measured', rows }} />);
      const items = rows.length ? screen.getAllByRole('listitem') : [];
      rows.forEach((r, i) => {
        const li = items[i];
        const word = isFour(r.pace) ? WORDS[r.pace] : null;
        if (word && r.basis) expect(li).toHaveTextContent(word);
        if (word && !r.basis) {
          expect(li).not.toHaveTextContent(word);
          expect(li).toHaveTextContent(ROW_NOT_MEASURED);
          expect(li.querySelector('.pace-meter')).toBeNull();
        }
        if (word && r.basis?.kind === 'estimate') expect(li).toHaveTextContent(ESTIMATE);
        if (r.pace === 'cannot') expect(li.querySelector('.pace-meter')).toBeNull();
      });
      unmount();
    }), { numRuns: 200 });
  });
});

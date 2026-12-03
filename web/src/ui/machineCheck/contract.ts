// The contract project 3's install manager fills (the server's twin is steward/services/machine_check.py; a test keeps
// the two in step). Nothing here grades a computer: a pace is a calm word, and a pace with no basis is not shown.
import type { MeterLevel } from '../Meter';

export type Pace = 'swift' | 'brisk' | 'steady' | 'unhurried' | 'later' | 'cannot';
export type Basis = { kind: 'measured'; at: string } | { kind: 'estimate' };
export type PaceRow = { feature: string; pace: Pace; number_text: string; needs_text?: string; basis?: Basis };
export type Facts = { memory_gb: number; cpus: number; disk_free_gb: number | null; laptop: boolean | null; gpu: { name: string; memory_gb: number } | null };
export type MachineCheckData = { state: 'measured' | 'not_measured'; rows: PaceRow[]; facts?: Facts; checked_at?: string };

export const LEVEL: Record<'swift' | 'brisk' | 'steady' | 'unhurried', MeterLevel> = { swift: 4, brisk: 3, steady: 2, unhurried: 1 };

/** A row of one of the four paces needs a basis (measured, with its time, or an estimate); a `cannot` row needs
 *  `needs_text`. Either missing and the row is shown as not measured. */
export function rowProblem(row: PaceRow): 'no_basis' | 'no_needs' | null {
  if (row.pace in LEVEL && !row.basis) return 'no_basis';
  if (row.pace === 'cannot' && !row.needs_text) return 'no_needs';
  return null;
}

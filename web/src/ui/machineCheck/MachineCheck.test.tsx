import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { MachineCheck } from './MachineCheck';
import { DESKTOP, LAPTOP, ESTIMATE, NOT_MEASURED, ROW_NOT_MEASURED, TIMED } from './copy';
import { LEVEL, rowProblem, type MachineCheckData } from './contract';

// Whole words, any case (the Global Constraints' list: pace is never graded).
const GRADED = /\b(fast|slow|good|great|poor|excellent|fair|weak|strong|bad|best|worst)\b/i;
const EST = { kind: 'estimate' as const };

const SAMPLE: MachineCheckData = { state: 'measured', rows: [
  { feature: 'Steward', pace: 'swift', number_text: '0.4 s a page', basis: EST },
  { feature: 'Reading PDFs', pace: 'unhurried', number_text: '40 s a statement', basis: { kind: 'measured', at: '2026-11-22T10:00:00Z' } },
  { feature: 'Hiding names', pace: 'brisk', number_text: '2 s a page', basis: EST },
  { feature: 'Ask', pace: 'later', number_text: '' },
  { feature: 'Reading photos', pace: 'cannot', number_text: '', needs_text: 'Needs a graphics card' },
] };

describe('MachineCheck', () => {
  it('leads with the not-measured line and no rows when nothing has been measured', () => {
    render(<MachineCheck data={{ state: 'not_measured', rows: [] }} />);
    expect(screen.getByText(NOT_MEASURED)).toBeInTheDocument();
    expect(screen.queryByText(TIMED)).toBeNull();
    expect(screen.queryAllByRole('listitem')).toHaveLength(0);
  });

  it('says what was timed, and gives each row its meter, its word and its number', () => {
    render(<MachineCheck data={SAMPLE} />);
    expect(screen.getByText(TIMED)).toBeInTheDocument();
    const [steward, pdfs] = screen.getAllByRole('listitem');
    expect(steward).toHaveTextContent('Steward');
    expect(steward).toHaveTextContent('Swift');
    expect(steward.querySelector('.pace-meter--l4')).not.toBeNull();
    expect(steward).toHaveTextContent(`0.4 s a page · ${ESTIMATE}`);
    expect(pdfs.querySelector('.pace-meter--l1')).not.toBeNull();
    expect(pdfs).not.toHaveTextContent(ESTIMATE);
  });

  it('a later row has an empty meter and the words "When you\'re ready"', () => {
    render(<MachineCheck data={SAMPLE} />);
    const ask = screen.getAllByRole('listitem')[3];
    expect(ask.querySelector('.pace-meter--l0')).not.toBeNull();
    expect(within(ask).getByText("When you're ready")).toBeInTheDocument();
  });

  it('a cannot row says what it needs, with no meter and no pace word', () => {
    render(<MachineCheck data={SAMPLE} />);
    const li = screen.getAllByRole('listitem')[4];
    expect(li).toHaveTextContent('Needs a graphics card');
    expect(li.querySelector('.pace-meter')).toBeNull();
    expect(li.textContent).not.toMatch(/Swift|Brisk|Steady|Unhurried/);
  });

  it('a row with a problem shows its feature as not measured, with no meter and no word', () => {
    const data: MachineCheckData = { state: 'measured', rows: [{ feature: 'Steward', pace: 'swift', number_text: '1 s' }] };
    expect(rowProblem(data.rows[0])).toBe('no_basis');
    render(<MachineCheck data={data} />);
    const li = screen.getByRole('listitem');
    expect(li).toHaveTextContent(`Steward${ROW_NOT_MEASURED}`);
    expect(li.querySelector('.pace-meter')).toBeNull();
    expect(li).not.toHaveTextContent('Swift');
  });

  it('the levels run swift 4 to unhurried 1', () => {
    expect(LEVEL).toEqual({ swift: 4, brisk: 3, steady: 2, unhurried: 1 });
  });

  it('never shows a graded word', () => {
    const { container } = render(<MachineCheck data={SAMPLE} />);
    expect(container.textContent).not.toMatch(GRADED);
    expect(`${TIMED} ${NOT_MEASURED} ${ROW_NOT_MEASURED}`).not.toMatch(GRADED);
  });

  it("shows Docker's memory, the disk, the laptop line and the graphics card below the rows", () => {
    const facts = { memory_gb: 7.8, cpus: 8, disk_free_gb: 120.0, laptop: true, gpu: { name: 'RTX 4070', memory_gb: 16 } };
    render(<MachineCheck data={{ ...SAMPLE, facts }} />);
    expect(screen.getByText('Docker has 7.8 GB of memory and 8 processors.')).toBeInTheDocument();
    expect(screen.getByText('120 GB of disk free.')).toBeInTheDocument();
    expect(screen.getByText(LAPTOP)).toBeInTheDocument();
    expect(screen.getByText('Graphics card: RTX 4070, 16 GB.')).toBeInTheDocument();
  });

  it("says one processor in the singular and shows a desktop line", () => {
    render(<MachineCheck data={{ ...SAMPLE, facts: { memory_gb: 16, cpus: 1, disk_free_gb: null, laptop: false, gpu: null } }} />);
    expect(screen.getByText('Docker has 16 GB of memory and 1 processor.')).toBeInTheDocument();
    expect(screen.getByText(DESKTOP)).toBeInTheDocument();
    expect(screen.queryByText(/of disk free/)).toBeNull();
    expect(screen.queryByText(/Graphics card/)).toBeNull();
  });

  it("shows no laptop line when it isn't known", () => {
    render(<MachineCheck data={{ ...SAMPLE, facts: { memory_gb: 8, cpus: 4, disk_free_gb: 50, laptop: null, gpu: null } }} />);
    expect(screen.queryByText(LAPTOP)).toBeNull();
    expect(screen.queryByText(DESKTOP)).toBeNull();
  });

  it('leaves the scene to the frame when scene is false', () => {
    const { container, rerender } = render(<MachineCheck data={SAMPLE} />);
    expect(container.querySelector('.mc__scene')).not.toBeNull();
    rerender(<MachineCheck data={SAMPLE} scene={false} />);
    expect(container.querySelector('.mc__scene')).toBeNull();
  });
});

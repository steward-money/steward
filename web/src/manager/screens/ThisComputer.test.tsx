import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { CheckStatus } from '../api';
import { ThisComputer } from './ThisComputer';

afterEach(() => vi.unstubAllGlobals());

const DATA: CheckStatus['data'] = {
  state: 'measured',
  rows: [{ feature: 'Opening pages', pace: 'swift', number_text: '0.2 s', basis: { kind: 'measured', at: '2026-11-25' } }],
  facts: { memory_gb: 7.8, cpus: 8, disk_free_gb: 120, laptop: null, gpu: null },
};
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

type World = { status: CheckStatus; link: () => Response };
function world(over: Partial<World> = {}) {
  const w: World = { status: { running: false, data: DATA, ask_laptop: false }, link: () => json({ link: 'http://localhost:8420/welcome#abc' }), ...over };
  const f = vi.fn(async (path: string, init?: RequestInit) => {
    if (path === '/api/machine-check' && init?.method === 'POST') { w.status = { ...w.status, running: false }; return json({}, 202); }
    if (path === '/api/machine-check') return json(w.status);
    if (path === '/api/laptop') { w.status = { ...w.status, ask_laptop: false }; return json(w.status); }
    if (path === '/api/setup-link') return w.link();
    return new Response(null, { status: 204 });
  });
  vi.stubGlobal('fetch', f);
  return { f, w };
}
const posted = (f: ReturnType<typeof world>['f'], path: string) => f.mock.calls.filter((c) => c[0] === path && c[1]?.method === 'POST');

describe('This computer', () => {
  it("sends the hints, runs the check and shows the rows with Docker's facts", async () => {
    const { f, w } = world();
    w.status = { running: false, data: null, ask_laptop: false };
    f.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === '/api/machine-check' && init?.method === 'POST') { w.status = { running: false, data: DATA, ask_laptop: false }; return json({}, 202); }
      if (path === '/api/machine-check') return json(w.status);
      return new Response(null, { status: 204 });
    });
    render(<ThisComputer pollMs={5} />);
    expect(screen.getByText('Step 2 of 6')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: 'This computer' })).toBeInTheDocument();
    expect(await screen.findByText('Opening pages')).toBeInTheDocument();
    expect(screen.getByText(/Docker has 7\.8 GB of memory and 8 processors/)).toBeInTheDocument();
    expect(screen.queryByText('Timing a few small jobs')).toBeNull();
    const hints = f.mock.calls.find((c) => c[0] === '/api/hints')!;
    expect(hints[1]!.method).toBe('POST');
    expect(Object.keys(JSON.parse(hints[1]!.body as string)).sort()).toEqual(['arch', 'battery', 'cores', 'os']);
    expect(posted(f, '/api/machine-check')).toHaveLength(1);
  });

  it('does not run the check again when one is kept', async () => {
    const { f } = world();
    render(<ThisComputer pollMs={5} />);
    await screen.findByText('Opening pages');
    expect(posted(f, '/api/machine-check')).toHaveLength(0);
  });

  it('says it is timing while the check runs', async () => {
    world({ status: { running: true, data: null, ask_laptop: false } });
    render(<ThisComputer pollMs={5} />);
    expect(await screen.findByText('Timing a few small jobs')).toBeInTheDocument();
  });

  it('asks whether this is a laptop only when it must, and saves the answer', async () => {
    const { f } = world({ status: { running: false, data: DATA, ask_laptop: true } });
    render(<ThisComputer pollMs={5} />);
    const group = await screen.findByRole('group', { name: 'Is this a laptop?' });
    expect(group).toContainElement(screen.getByRole('button', { name: 'Yes' }));
    fireEvent.click(screen.getByRole('button', { name: 'No' }));
    await vi.waitFor(() => expect(screen.queryByRole('group')).toBeNull());
    const call = posted(f, '/api/laptop')[0]!;
    expect(JSON.parse(call[1]!.body as string)).toEqual({ laptop: false });
  });

  it('does not ask when it need not', async () => {
    world();
    render(<ThisComputer pollMs={5} />);
    await screen.findByText('Opening pages');
    expect(screen.queryByText('Is this a laptop?')).toBeNull();
  });

  it('Continue opens the link once and leaves a line that stays, with the link to open by hand', async () => {
    const { f } = world();
    const open = vi.fn();
    vi.stubGlobal('open', open);
    render(<ThisComputer pollMs={5} />);
    await screen.findByText('Opening pages');
    const go = screen.getByRole('button', { name: 'Continue' });
    fireEvent.click(go);
    expect(await screen.findByText(/Opened in your browser\./)).toBeInTheDocument();
    expect(open).toHaveBeenCalledTimes(1);
    expect(open).toHaveBeenCalledWith('http://localhost:8420/welcome#abc', '_blank', 'noopener');
    const hand = screen.getByRole('link', { name: 'If nothing opened, open your account page.' });
    expect(hand).toHaveAttribute('href', 'http://localhost:8420/welcome#abc');
    expect(hand).toHaveAttribute('target', '_blank');
    expect(hand).toHaveAttribute('rel', 'noopener noreferrer');
    expect(posted(f, '/api/setup-link')).toHaveLength(1);
  });

  it('Restore from a backup shows only where the window can offer it', async () => {
    const view = (v: object) => {
      const { f } = world();
      const base = f.getMockImplementation()!;
      f.mockImplementation(async (path: string, init?: RequestInit) => (path === '/api/restore-from' ? json(v) : base(path, init)));
    };
    const onRestore = vi.fn();
    view({ can: true, folder: null });
    const first = render(<ThisComputer pollMs={5} onRestore={onRestore} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Restore from a backup' }));
    expect(onRestore).toHaveBeenCalledTimes(1);
    first.unmount();
    view({ can: false, why: 'has_account', folder: 'C:\\Backups' });
    const bound = render(<ThisComputer pollMs={5} onRestore={onRestore} />);
    expect(await screen.findByRole('button', { name: 'Restore from a backup' })).toBeInTheDocument();
    bound.unmount();
    view({ can: false, why: 'has_account', folder: null });
    render(<ThisComputer pollMs={5} onRestore={onRestore} />);
    await screen.findByText('Opening pages');
    expect(screen.queryByRole('button', { name: 'Restore from a backup' })).toBeNull();
  });

  it('Check again runs the check again', async () => {
    const { f } = world();
    render(<ThisComputer pollMs={5} />);
    await screen.findByText('Opening pages');
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await vi.waitFor(() => expect(posted(f, '/api/machine-check')).toHaveLength(1));
  });

  it('says Steward already has an account and offers to open it', async () => {
    world({ link: () => json({ already: true }) });
    const open = vi.fn();
    vi.stubGlobal('open', open);
    render(<ThisComputer pollMs={5} />);
    await screen.findByText('Opening pages');
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    expect(await screen.findByText(/Steward already has an account\./)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open Steward' })).toHaveAttribute('href', 'http://localhost:8420');
    expect(open).not.toHaveBeenCalled();
  });

  it("says the answer couldn't be used when the link is refused", async () => {
    world({ link: () => json({ error: 'bad_answer' }, 502) });
    const open = vi.fn();
    vi.stubGlobal('open', open);
    render(<ThisComputer pollMs={5} />);
    await screen.findByText('Opening pages');
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    expect(await screen.findByRole('alert')).toHaveTextContent("Steward's answer couldn't be used. Try Continue again.");
    expect(open).not.toHaveBeenCalled();
  });

  it('in the first run Continue moves on to phone access once the account page is open, with its link', async () => {
    world();
    vi.stubGlobal('open', vi.fn());
    const next = vi.fn();
    render(<ThisComputer pollMs={5} onNext={next} />);
    await screen.findByText('Opening pages');
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    await vi.waitFor(() => expect(next).toHaveBeenCalledWith('http://localhost:8420/welcome#abc'));
  });

  it('moves on with no link when Steward already has an account, and not at all when the link was refused', async () => {
    world({ link: () => json({ already: true }) });
    const next = vi.fn();
    const first = render(<ThisComputer pollMs={5} onNext={next} />);
    await screen.findByText('Opening pages');
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    await vi.waitFor(() => expect(next).toHaveBeenCalledWith(null));
    first.unmount();
    world({ link: () => json({ error: 'bad_answer' }, 502) });
    const refused = vi.fn();
    render(<ThisComputer pollMs={5} onNext={refused} />);
    await screen.findByText('Opening pages');
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    await screen.findByRole('alert');
    expect(refused).not.toHaveBeenCalled();
  });
});

import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ModelProgress } from '../api';
import * as C from '../copy';
import copySource from '../copy.ts?raw';
import { MODEL_ERRORS } from '../copy';
import { AskModel } from './AskModel';

afterEach(() => vi.unstubAllGlobals());

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const view = (over: Partial<ModelProgress> = {}): ModelProgress => ({
  where: null, choices: { docker: false, app: false, scans: false }, have: { sorting: false, scans: false }, error: null, pull: null, changing: null, ...over,
});
const DOCKER = { docker: true, app: false, scans: true };
const APP = { docker: false, app: true, scans: false };

/** The manager's model routes and machine check; every write is noted with its body. */
function world(start: ModelProgress, gpu: { name: string; memory_gb: number } | null = null) {
  const w = {
    now: start, writes: [] as [string, unknown][], app: { answering: false, version: null as string | null },
    after: {} as Record<string, ModelProgress>,
  };
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    if (path === '/api/machine-check') {
      return json({ running: false, ask_laptop: false, data: { state: 'measured', rows: [], facts: { memory_gb: 16, cpus: 8, disk_free_gb: 200, laptop: false, gpu } } });
    }
    if (method === 'GET' && path === '/api/ask/model') return json(w.now);
    w.writes.push([path, init?.body ? JSON.parse(init.body as string) : null]);
    if (path === '/api/ask/model/app-check') return json(w.app);
    if (w.after[path]) w.now = w.after[path];
    return json({}, 202);
  }));
  return w;
}
const show = () => render(<AskModel pollMs={5} onClose={() => {}} />);
const NVIDIA = { name: 'NVIDIA RTX 4070', memory_gb: 12 };
/** The manager's change of where while it runs, as GET /api/ask/model says it. */
const change = (where: 'docker' | 'app' | null, stage: 'downloading' | 'starting' = 'starting', done: number | null = null, total: number | null = null) =>
  ({ where, stage, done_bytes: done, total_bytes: total });

describe('AskModel', () => {
  it('with an NVIDIA card offers Docker only, named by the card, and never the app', async () => {
    const w = world(view({ choices: DOCKER }), NVIDIA);
    show();
    expect(await screen.findByText('On your graphics card (NVIDIA RTX 4070), in Docker')).toBeInTheDocument();
    expect(screen.getByText(C.IN_DOCKER_LINE)).toBeInTheDocument();
    expect(screen.queryByText(C.D13)).toBeNull();
    expect(screen.queryByText(/Ollama's own app/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: C.USE_CARD }));
    await vi.waitFor(() => expect(w.writes).toEqual([['/api/ask/model/where', { where: 'docker' }]]));
  });

  it('follows a change of where until the manager has made it', async () => {
    const w = world(view({ choices: DOCKER }), NVIDIA);
    w.after['/api/ask/model/where'] = view({ choices: DOCKER, changing: change('docker', 'downloading') });
    show();
    fireEvent.click(await screen.findByRole('button', { name: C.USE_CARD }));
    await vi.waitFor(() => expect(w.writes).toHaveLength(1));
    expect(screen.queryByRole('button', { name: /^Download the sorting model/ })).toBeNull();      // not there yet
    w.now = view({ where: 'docker', choices: DOCKER });                                            // a moment later
    expect(await screen.findByRole('button', { name: /^Download the sorting model/ })).toBeInTheDocument();
  });

  it('says why a change of where failed once the manager reports it', async () => {
    const w = world(view({ choices: APP }));
    w.app = { answering: true, version: '0.9.1' };
    show();
    fireEvent.click(await screen.findByRole('button', { name: C.CHECK_OLLAMA }));
    fireEvent.click(await screen.findByRole('button', { name: C.USE_OLLAMA }));
    await vi.waitFor(() => expect(w.writes.at(-1)).toEqual(['/api/ask/model/where', { where: 'app' }]));
    w.now = view({ choices: APP, error: 'no_ollama' });
    expect(await screen.findByText(MODEL_ERRORS.no_ollama)).toBeInTheDocument();
  });

  it("shows Ollama's download in Docker with its sizes, then its start, with no button to press again until it is done", async () => {
    const w = world(view({ choices: DOCKER }), NVIDIA);
    w.after['/api/ask/model/where'] = view({ choices: DOCKER, changing: change('docker', 'downloading') });
    const { container } = show();
    fireEvent.click(await screen.findByRole('button', { name: C.USE_CARD }));
    expect(await screen.findByText(C.OLLAMA_DOWNLOADING)).toBeInTheDocument();
    expect(container.querySelector('.manager-dots')).not.toBeNull();
    expect(screen.getByRole('button', { name: C.USE_CARD })).toBeDisabled();
    w.now = view({ choices: DOCKER, changing: change('docker', 'downloading', 4e8, 1.2e9) });
    const bar = await screen.findByRole('progressbar', { name: C.OLLAMA_DOWNLOADING });
    expect((bar as HTMLProgressElement).value).toBe(4e8);
    expect((bar as HTMLProgressElement).max).toBe(1.2e9);
    expect(screen.getByText('Downloading Ollama, 0.4 of 1.2 GB')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: C.USE_CARD })).toBeDisabled();
    w.now = view({ where: 'docker', choices: DOCKER, changing: change('docker') });
    expect(await screen.findByText(C.OLLAMA_STARTING)).toBeInTheDocument();
    expect(screen.queryByRole('progressbar')).toBeNull();
    expect(screen.getByRole('button', { name: C.getSorting('6.6') })).toBeDisabled();
    expect(screen.getByRole('button', { name: C.STOP_USING })).toBeDisabled();
    w.now = view({ where: 'docker', choices: DOCKER });
    await vi.waitFor(() => expect(screen.queryByText(C.OLLAMA_STARTING)).toBeNull());
    expect(screen.getByRole('button', { name: C.getSorting('6.6') })).toBeEnabled();
    expect(screen.getByRole('button', { name: C.STOP_USING })).toBeEnabled();
    expect(w.writes).toEqual([['/api/ask/model/where', { where: 'docker' }]]);
  });

  it("shows the gateway being pointed at Ollama's app while it runs", async () => {
    const w = world(view({ choices: APP }));
    w.app = { answering: true, version: '0.9.1' };
    w.after['/api/ask/model/where'] = view({ choices: APP, changing: change('app') });
    show();
    fireEvent.click(await screen.findByRole('button', { name: C.CHECK_OLLAMA }));
    fireEvent.click(await screen.findByRole('button', { name: C.USE_OLLAMA }));
    expect(await screen.findByText(C.APP_CONNECTING)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: C.USE_OLLAMA })).toBeDisabled();
    expect(screen.getByRole('button', { name: C.CHECK_OLLAMA })).toBeDisabled();
    w.now = view({ where: 'app', choices: APP });
    expect(await screen.findByRole('button', { name: C.getSorting('6.6') })).toBeEnabled();
    expect(screen.queryByText(C.APP_CONNECTING)).toBeNull();
  });

  it('shows the model stopping while it runs, then that it is kept', async () => {
    const w = world(view({ where: 'docker', choices: DOCKER, have: { sorting: true, scans: false } }), NVIDIA);
    w.after['/api/ask/model/where'] = view({ where: 'docker', choices: DOCKER, have: { sorting: true, scans: false }, changing: change(null) });
    show();
    fireEvent.click(await screen.findByRole('button', { name: C.STOP_USING }));
    expect(await screen.findByText(C.MODEL_STOPPING)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: C.STOP_USING })).toBeDisabled();
    w.now = view({ where: null, choices: DOCKER, have: { sorting: true, scans: false } });
    expect(await screen.findByText(C.STOPPED_USING)).toBeInTheDocument();
    expect(screen.queryByText(C.MODEL_STOPPING)).toBeNull();
  });

  it('follows a try again after a change that failed, with the old error gone', async () => {
    const w = world(view({ choices: DOCKER, error: 'offline' }), NVIDIA);
    w.after['/api/ask/model/where'] = view({ choices: DOCKER, changing: change('docker', 'downloading') });
    show();
    expect(await screen.findByRole('alert')).toHaveTextContent(MODEL_ERRORS.offline);
    fireEvent.click(screen.getByRole('button', { name: C.USE_CARD }));
    expect(await screen.findByText(C.OLLAMA_DOWNLOADING)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
    w.now = view({ where: 'docker', choices: DOCKER });
    expect(await screen.findByRole('button', { name: C.getSorting('6.6') })).toBeInTheDocument();
  });

  it('names no card in the Docker heading when the machine check has no card name', async () => {
    world(view({ choices: DOCKER }), null);
    show();
    expect(await screen.findByText('On your graphics card, in Docker')).toBeInTheDocument();
    expect(screen.queryByText(/\(\)/)).toBeNull();
  });

  it("shows D13's sentence in full before Ollama's app can be chosen, and keeps it once chosen", async () => {
    const w = world(view({ choices: APP }));
    w.app = { answering: true, version: '0.9.1' };
    show();
    const d13 = await screen.findByText(C.D13);
    expect(d13.className).not.toContain('muted');
    expect(screen.queryByRole('button', { name: C.USE_OLLAMA })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: C.CHECK_OLLAMA }));
    fireEvent.click(await screen.findByRole('button', { name: C.USE_OLLAMA }));
    await vi.waitFor(() => expect(w.writes.at(-1)).toEqual(['/api/ask/model/where', { where: 'app' }]));
  });

  it('keeps D13 on the screen once the app is in use', async () => {
    world(view({ where: 'app', choices: APP }));
    show();
    expect(await screen.findByText(C.D13)).toBeInTheDocument();
  });

  it("offers Use Ollama's app only after Ollama answers, and says so plainly when it doesn't", async () => {
    const w = world(view({ choices: APP }));
    show();
    fireEvent.click(await screen.findByRole('button', { name: C.CHECK_OLLAMA }));
    expect(await screen.findByText(C.NO_OLLAMA)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: C.USE_OLLAMA })).toBeNull();
    w.app = { answering: true, version: '0.9.1' };
    fireEvent.click(screen.getByRole('button', { name: C.CHECK_OLLAMA }));
    expect(await screen.findByText('Ollama 0.9.1 is answering.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: C.USE_OLLAMA })).toBeInTheDocument();
  });

  it('never suggests a setting that would make Ollama listen on the network', async () => {
    world(view({ choices: APP }));
    const { container } = show();
    await screen.findByText(C.D13);
    fireEvent.click(screen.getByRole('button', { name: C.CHECK_OLLAMA }));
    await screen.findByText(C.NO_OLLAMA);
    expect(container.textContent).not.toMatch(/OLLAMA_HOST|0\.0\.0\.0/);
    expect(copySource).not.toMatch(/OLLAMA_HOST|0\.0\.0\.0/);
  });

  it('on Linux without a card says what sorting needs and offers nothing to download', async () => {
    world(view());
    show();
    expect(await screen.findByText(C.NEEDS_CARD)).toBeInTheDocument();
    const guide = screen.getByRole('link', { name: 'by hand' });
    expect(guide).toHaveAttribute('href', C.GPU_GUIDE);
    expect(guide).toHaveAttribute('target', '_blank');
    expect(guide).toHaveAttribute('rel', expect.stringContaining('noopener'));
    expect(screen.queryByRole('button', { name: /Use|Download|Check/ })).toBeNull();
  });

  it('shows a download with its sizes, and without numbers when there are none', async () => {
    const w = world(view({ where: 'docker', choices: DOCKER, pull: { which: 'sorting', state: 'pulling', done_bytes: 3.3e9, total_bytes: 6.6e9 } }), NVIDIA);
    const { container } = show();
    expect(await screen.findByText(/Downloading/)).toBeInTheDocument();
    const bar = container.querySelector('progress') as HTMLProgressElement;
    expect(bar.value).toBe(3.3e9);
    expect(bar.max).toBe(6.6e9);
    expect(screen.getByText(/3\.3 of 6\.6 GB/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: C.STOP_DOWNLOAD })).toBeInTheDocument();
    w.now = view({ where: 'docker', choices: DOCKER, pull: { which: 'sorting', state: 'pulling', done_bytes: null, total_bytes: null } });
    await vi.waitFor(() => expect(container.querySelector('progress')).toBeNull());
    expect(container.querySelector('.manager-dots')).not.toBeNull();
  });

  it('stops a download, says it carries on later, and offers it again', async () => {
    const w = world(view({ where: 'docker', choices: DOCKER, pull: { which: 'sorting', state: 'pulling', done_bytes: null, total_bytes: null } }), NVIDIA);
    w.after['/api/ask/model/cancel'] = view({ where: 'docker', choices: DOCKER, pull: { which: 'sorting', state: 'stopped', done_bytes: 1e9, total_bytes: 6.6e9 } });
    show();
    fireEvent.click(await screen.findByRole('button', { name: C.STOP_DOWNLOAD }));
    expect(await screen.findByText(C.DOWNLOAD_STOPPED)).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: C.getSorting('6.6') }));
    await vi.waitFor(() => expect(w.writes.at(-1)).toEqual(['/api/ask/model/pull', { which: 'sorting' }]));
  });

  it('scanned pages are offered only where the card has the memory', async () => {
    world(view({ where: 'docker', choices: { docker: true, app: false, scans: false } }), { name: 'NVIDIA GTX 1650', memory_gb: 4 });
    show();
    expect(await screen.findByRole('button', { name: C.getSorting('6.6') })).toBeInTheDocument();
    expect(screen.getByText(C.SCANS_NEED)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: C.getScans('7.2') })).toBeNull();
  });

  it('shows a ready model with its check, and offers the other one', async () => {
    world(view({ where: 'docker', choices: DOCKER, have: { sorting: true, scans: false } }), NVIDIA);
    show();
    expect(await screen.findByText(C.SORTING_READY)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: C.getScans('7.2') })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: C.getSorting('6.6') })).toBeNull();
  });

  it('stop using the model says it is kept and offers it again', async () => {
    const w = world(view({ where: 'docker', choices: DOCKER, have: { sorting: true, scans: false } }), NVIDIA);
    w.after['/api/ask/model/where'] = view({ where: null, choices: DOCKER, have: { sorting: true, scans: false } });
    show();
    fireEvent.click(await screen.findByRole('button', { name: C.STOP_USING }));
    expect(await screen.findByText(C.STOPPED_USING)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: C.USE_AGAIN }));
    await vi.waitFor(() => expect(w.writes.at(-1)).toEqual(['/api/ask/model/where', { where: 'docker' }]));
  });

  it.each(Object.keys(MODEL_ERRORS) as (keyof typeof MODEL_ERRORS)[])('says the words for %s', async (code) => {
    world(view({ error: code, choices: DOCKER }), NVIDIA);
    show();
    expect(await screen.findByRole('alert')).toHaveTextContent(MODEL_ERRORS[code]);
  });

  it('links Ollama in a new tab', async () => {
    world(view({ choices: APP }));
    show();
    const link = await screen.findByRole('link', { name: 'Ollama' });
    expect(link).toHaveAttribute('href', C.OLLAMA_URL);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', expect.stringContaining('noopener'));
  });
});

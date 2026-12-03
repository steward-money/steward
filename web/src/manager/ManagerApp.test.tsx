import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ManagerApp } from './ManagerApp';
import { setManagerToken } from './api';

const answer = (state: object) => vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(state), { status: 200 })));
const base = { tag: 'v0.1.2', docker: true, download_bytes: 1000, running: false, existing: { own: false, foreign: [] } };
const CODE = 'a'.repeat(43);
afterEach(() => { vi.unstubAllGlobals(); setManagerToken(null); });

describe('the setup window', () => {
  it.each([
    ['no code', null, base, "Open Steward's setup window"],
    ['no docker', CODE, { ...base, docker: false }, "Steward can't reach Docker"],
    ["someone else's install", CODE, { ...base, existing: { own: false, foreign: [{ kind: 'container', name: 'steward-steward-1', why: 'project' }] } }, 'Steward is already on this computer'],
  ])('%s opens on %s', async (_n, token, state, heading) => {
    answer(state);
    render(<ManagerApp token={token} />);
    expect(await screen.findByRole('heading', { level: 1, name: heading })).toBeInTheDocument();
  });

  it('keeps one polite region in the page from the first paint to the screen it opens on', async () => {
    answer(base);
    render(<ManagerApp token={CODE} />);
    const said = screen.getByTestId('live-said');
    expect(await screen.findByRole('heading', { level: 1, name: "Here's what happens" })).toBeInTheDocument();
    expect(screen.getByTestId('live-said')).toBe(said);
  });

  it("a fresh computer opens on Here's what happens", async () => {
    answer({ ...base, download_bytes: 130_000_000 });
    render(<ManagerApp token={CODE} />);
    expect(await screen.findByRole('heading', { level: 1, name: "Here's what happens" })).toBeInTheDocument();
    expect(screen.getByText('Download Steward').closest('li')).toHaveTextContent('130 MB');
  });

  it('Start moves to Starting Steward', async () => {
    const f = vi.fn(async (path: string) => new Response(JSON.stringify(path === '/api/state' ? base : { steps: [], error: null, finished: false, stopped: false }), { status: 200 }));
    vi.stubGlobal('fetch', f);
    render(<ManagerApp token={CODE} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Start' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Starting Steward' })).toBeInTheDocument();
  });

  it('opens the refusal, not Starting, when Start finds something of someone else', async () => {
    const found = { kind: 'container', name: 'steward-steward-1', why: 'project' };
    let asked = 0;
    vi.stubGlobal('fetch', vi.fn(async (path: string) => {
      const body = path === '/api/state' ? (asked++ ? { ...base, existing: { own: false, foreign: [found] } } : base)
        : { steps: [], error: 'existing', finished: true, stopped: false };
      return new Response(JSON.stringify(body), { status: 200 });
    }));
    render(<ManagerApp token={CODE} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Start' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Steward is already on this computer' })).toBeInTheDocument();
  });

  it("this window's own install opens on Steward, and Check this computer goes to This computer", async () => {
    vi.stubGlobal('fetch', vi.fn(async (path: string) => {
      const body = path === '/api/state' ? { ...base, running: true, existing: { own: true, foreign: [] } }
        : { running: false, data: null, ask_laptop: false };
      return new Response(JSON.stringify(body), { status: 200 });
    }));
    render(<ManagerApp token={CODE} />);
    expect(await screen.findByRole('heading', { level: 1, name: 'Steward' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Start' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Check this computer' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'This computer' })).toBeInTheDocument();
  });

  it('asks the manager for nothing when there is no code', () => {
    const f = vi.fn();
    vi.stubGlobal('fetch', f);
    render(<ManagerApp token={null} />);
    expect(f).not.toHaveBeenCalled();
  });

  it('links Docker Desktop', async () => {
    answer({ ...base, docker: false });
    render(<ManagerApp token={CODE} />);
    expect(await screen.findByRole('link', { name: 'Docker Desktop' })).toHaveAttribute('href', 'https://www.docker.com/products/docker-desktop/');
  });

  it('lists what it found and offers no Start beside an earlier install', async () => {
    answer({ ...base, existing: { own: false, foreign: [{ kind: 'container', name: 'steward-steward-1', why: 'project' }, { kind: 'volume', name: 'steward_steward-data', why: 'volume' }] } });
    render(<ManagerApp token={CODE} />);
    await screen.findByRole('heading', { level: 1, name: 'Steward is already on this computer' });
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual(['steward-steward-1', 'steward_steward-data']);
    expect(screen.getByText('Open it as you did before, at http://localhost:8420.')).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('manages an earlier install as it is, then opens on Steward, and Reset a password opens its screen', async () => {
    const found = { kind: 'container', name: 'steward-steward-1', why: 'project' };
    const caps = ['paths', 'backups', 'restore', 'remove-kept', 'reset-password-stdin', 'people-json'];
    let adopted = false;
    vi.stubGlobal('fetch', vi.fn(async (path: string) => {
      if (path === '/api/adopt') { adopted = true; return new Response('{}', { status: 200 }); }
      const body = path === '/api/state'
        ? (adopted ? { ...base, running: true, caps, existing: { own: false, foreign: [] }, adopted: { name: 'steward-steward-1', data_shown: 'D', version: '0.2.0' } }
          : { ...base, existing: { own: false, foreign: [found] }, adoptable: { name: 'steward-steward-1', running: true, data_shown: 'D' }, adopt_blocked: null })
        : path === '/api/members' ? [{ username: 'kit', display_name: 'Kit', person: 'Person 2' }]
        : { enabled: true, checking: false, by_hand: false, notice: null, phase: null };
      return new Response(JSON.stringify(body), { status: 200 });
    }));
    render(<ManagerApp token={CODE} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Manage it here' }));
    expect(await screen.findByText('Managed here as it is.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Reset a password' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Reset a password' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Back to Steward' }));
    expect(await screen.findByText('Managed here as it is.')).toBeInTheDocument();
  });

  it('opens on Updating when an update was found unfinished, and on Steward when it ended', async () => {
    const progress = { phase: 'stuck', error: 'restore', from: '0.2.0', to: '0.3.0', download: [0, 0], lines: [], next_line: null, running: false };
    const own = { ...base, running: true, existing: { own: true, foreign: [] } };
    const serve = (p: object) => vi.stubGlobal('fetch', vi.fn(async (path: string) => new Response(JSON.stringify(
      path === '/api/state' ? own : path === '/api/update/progress' ? p : { enabled: true, checking: false, by_hand: false, notice: null }), { status: 200 })));
    serve(progress);
    const { unmount } = render(<ManagerApp token={CODE} />);
    expect(await screen.findByRole('heading', { level: 1, name: 'Updating Steward' })).toBeInTheDocument();
    unmount();
    serve({ ...progress, phase: 'rolled_back' });
    render(<ManagerApp token={CODE} />);
    expect(await screen.findByRole('heading', { level: 1, name: 'Steward' })).toBeInTheDocument();
  });

  it('Steward opens the Ask screen from its row and comes back with a fresh state', async () => {
    let ask = { on: false, kept: false, ready: false };
    const states: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (path: string) => {
      if (path === '/api/state') states.push(path);
      return new Response(JSON.stringify(
        path === '/api/state' ? { ...base, running: true, existing: { own: true, foreign: [] }, ask }
          : path === '/api/ask' ? { phase: 'off', error: null, download: [0, 0], kept: false, key: false, paired: false, code: null, code_seconds: null, key_note: null }
            : { enabled: true, checking: false, by_hand: false, notice: null, running: false, data: null, ask_laptop: false, phase: null }), { status: 200 });
    }));
    render(<ManagerApp token={CODE} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Ask' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Ask' })).toBeInTheDocument();
    ask = { on: true, kept: false, ready: true };
    fireEvent.click(await screen.findByRole('button', { name: 'Back' }));
    expect(await screen.findByText('Ask is on.')).toBeInTheDocument();
    expect(states).toHaveLength(2);
  });

  it('Steward opens the phone screen from its row, with no caption', async () => {
    vi.stubGlobal('fetch', vi.fn(async (path: string) => new Response(JSON.stringify(
      path === '/api/state' ? { ...base, running: true, existing: { own: true, foreign: [] }, phone: { on: true, address: 'https://steward.tail1234.ts.net' } }
        : path === '/api/phone' ? { phase: 'on', error: null, login_url: null, tailnet: 'alex@example.com', missing: [], address: 'https://steward.tail1234.ts.net', name: 'steward.tail1234.ts.net' }
        : { enabled: true, checking: false, by_hand: false, notice: null, running: false, data: null, ask_laptop: false, phase: null }), { status: 200 })));
    render(<ManagerApp token={CODE} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Show the code' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Reach it from your phone' })).toBeInTheDocument();
    expect(screen.queryByText(/^Step \d of 6/)).toBeNull();
    fireEvent.click(await screen.findByRole('button', { name: 'Back' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Steward' })).toBeInTheDocument();
  });

  it('Restore from a backup opens its screen from This computer, and closing it asks the state again', async () => {
    const view = { folder: null, suggested: '/home/sam/Documents/Steward backups', kind: 'linux', can: true, why: null, status: null, running: true };
    let states = 0;
    vi.stubGlobal('fetch', vi.fn(async (path: string) => {
      if (path === '/api/state') states += 1;
      return new Response(JSON.stringify(
        path === '/api/state' ? { ...base, running: true, existing: { own: true, foreign: [] } }
          : path === '/api/restore-from' ? view : { running: false, data: null, ask_laptop: false }), { status: 200 });
    }));
    render(<ManagerApp token={CODE} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Check this computer' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Restore from a backup' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Restore from a backup' })).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: 'Make a new account instead' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'This computer' })).toBeInTheDocument();
    expect(states).toBe(2);
  });

  it('with no code in the address says how to open the window from Docker Desktop, in three steps', () => {
    render(<ManagerApp token={null} />);
    const steps = screen.getAllByRole('listitem').map((li) => li.textContent);
    expect(steps).toEqual(['Open Docker Desktop.', 'Under Containers, press the play button beside steward-manager.', 'Open its Logs and open the address at the bottom.']);
    expect(screen.getByRole('link', { name: 'Docker Desktop' })).toHaveAttribute('href', 'https://www.docker.com/products/docker-desktop/');
    expect(screen.getByText('The address carries a code that changes each time the window starts.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: "Steward's release notes" })).toBeInTheDocument();
  });

  it('says the same when the code is from an earlier start', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ error: 'unauthorized' }), { status: 401 })));
    render(<ManagerApp token={CODE} />);
    expect(await screen.findByRole('heading', { level: 1, name: "Open Steward's setup window" })).toBeInTheDocument();
    expect(screen.getAllByRole('listitem')).toHaveLength(3);
  });

  it('says the window closed itself when the server stops answering, and how to open it again', async () => {
    let up = true;
    vi.stubGlobal('fetch', vi.fn(async (path: string) => {
      if (!up) throw new TypeError('Failed to fetch');
      return new Response(JSON.stringify(path === '/api/state' ? { ...base, running: true, existing: { own: true, foreign: [] } } : {}), { status: 200 });
    }));
    render(<ManagerApp token={CODE} />);
    const check = await screen.findByRole('button', { name: 'Stop Steward' });
    up = false;
    fireEvent.click(check);
    expect(await screen.findByRole('heading', { level: 1, name: "Steward's setup window is closed" })).toBeInTheDocument();
    expect(screen.getByText('It closes itself after 15 minutes with nothing going. Steward keeps running.')).toBeInTheDocument();
    expect(screen.getAllByRole('listitem')).toHaveLength(3);
  });

  it('never shows the terminal as the only way back', () => {
    render(<ManagerApp token={null} />);
    const text = document.body.textContent ?? '';
    expect(text.indexOf('Open Docker Desktop.')).toBeGreaterThanOrEqual(0);
    expect(text.indexOf('Open Docker Desktop.')).toBeLessThan(text.indexOf('Started from a terminal?'));
  });
});

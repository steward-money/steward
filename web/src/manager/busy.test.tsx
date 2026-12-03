import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import * as C from './copy';
import { Ask } from './screens/Ask';
import { AskModel } from './screens/AskModel';
import { Backups } from './screens/Backups';
import { Installed } from './screens/Installed';
import { Overview } from './screens/Overview';
import { Phone } from './screens/Phone';
import { Refused } from './screens/Refused';
import { Starting } from './screens/Starting';
import { Updating } from './screens/Updating';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

/** The manager while another run holds its claim: reads answer from `gets`, every change answers 409 busy, naming
 *  `who` when it is given. /api/busy names it too, until `w.free` says the run is over. */
function claimed(gets: Record<string, unknown> = {}, who?: string) {
  const w = { free: false, answer: null as null | (() => Response) };
  const f = vi.fn(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    if (method !== 'GET') return w.answer ? w.answer() : json(who ? { error: 'busy', who } : { error: 'busy' }, 409);
    if (path === '/api/busy') return json({ who: w.free ? null : who ?? 'start' });
    return path in gets ? json(gets[path]) : json({}, 404);
  });
  vi.stubGlobal('fetch', f);
  return w;
}
const said = async () => {
  const line = await screen.findByText(C.BUSY);
  expect(line).toHaveAttribute('role', 'alert');     // announced like the window's other status lines
  expect(line).toHaveClass('manager-error');
};

const POLL = { steps: [{ id: 'download', state: 'running', done_bytes: 1, total_bytes: 2 }, { id: 'check', state: 'waiting', done_bytes: 0, total_bytes: 0 },
  { id: 'start', state: 'waiting', done_bytes: 0, total_bytes: 0 }], error: null, finished: false, stopped: false };
const GPU = { running: false, ask_laptop: false, data: { state: 'measured', rows: [], facts: { memory_gb: 16, cpus: 8, disk_free_gb: 200, laptop: false, gpu: { name: 'NVIDIA RTX 4070', memory_gb: 12 } } } };

describe('the busy line', () => {
  it('names what holds the claim, in one line from the copy table', async () => {
    claimed({}, 'phone');
    render(<Overview downloadBytes={null} onStarted={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: C.START }));
    expect(await screen.findByText("Phone access is changing. Try again when it's done.")).toHaveAttribute('role', 'alert');
  });

  it('says what holds the claim while a restore folder is chosen', () => {
    expect(C.busyLine('restore_folder')).toBe("Steward is being pointed at your backups. Try again when it's done.");
  });

  it.each(Object.keys(C.BUSY_WHO))('has a line for %s, the manager\'s word for its run', (who) => {
    expect(C.busyLine(who)).toBe(`${C.BUSY_WHO[who]} Try again when it's done.`);
  });

  it('says a window that stepped aside starts nothing new, and which one to open', async () => {
    expect(C.busyLine('window')).toBe('This setup window updated and is closing, so it starts nothing new. In Docker Desktop, press the play button beside steward-manager to open the new one.');
    claimed({}, 'window');
    render(<Overview downloadBytes={null} onStarted={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: C.START }));
    expect(await screen.findByText(C.WINDOW_CLOSING)).toHaveAttribute('role', 'alert');
  });

  it('says the general line for an answer that names nothing', () => {
    expect(C.busyLine(undefined)).toBe(C.BUSY);
    expect(C.busyLine('something new')).toBe(C.BUSY);
  });

  it('goes once the manager says nothing holds the claim any more', async () => {
    const w = claimed({ '/api/phone': { phase: 'off', error: null, login_url: null, tailnet: null, missing: [], address: null, name: null }, '/api/machine-check': GPU }, 'update');
    render(<Phone pollMs={5} settingsPollMs={5} onClose={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: C.TURN_ON }));
    expect(await screen.findByText(C.busyLine('update'))).toBeInTheDocument();
    w.free = true;
    await waitFor(() => expect(screen.queryByText(C.busyLine('update'))).toBeNull());
  });

  it('goes once the next change is answered', async () => {
    const w = claimed({}, 'restore');
    const started = vi.fn();
    render(<Overview downloadBytes={null} onStarted={started} />);
    fireEvent.click(screen.getByRole('button', { name: C.START }));
    expect(await screen.findByText(C.busyLine('restore'))).toBeInTheDocument();
    w.answer = () => json({}, 202);
    fireEvent.click(screen.getByRole('button', { name: C.START }));
    await waitFor(() => expect(started).toHaveBeenCalled());
    expect(screen.queryByText(C.busyLine('restore'))).toBeNull();
  });
});

describe('a change the manager answers busy to', () => {
  it('Overview: Start', async () => {
    claimed();
    render(<Overview downloadBytes={null} onStarted={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: C.START }));
    await said();
  });

  it('Starting: Stop', async () => {
    claimed({ '/api/progress': POLL });
    render(<Starting pollMs={5} holdMs={5} onDone={() => {}} onExisting={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: C.STOP }));
    await said();
  });

  it('Installed: Stop and Start again', async () => {
    claimed();
    const { unmount } = render(<Installed running onCheck={() => {}} onStart={() => {}} onUpdate={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: C.STOP }));
    await said();
    unmount();
    render(<Installed running={false} onCheck={() => {}} onStart={() => {}} onUpdate={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: C.START_AGAIN }));
    await said();
  });

  it('Installed: Stop managing it here', async () => {
    claimed();
    render(<Installed running adopted adoptedName="steward-steward-1" onCheck={() => {}} onStart={() => {}} onUpdate={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: C.STOP_MANAGING }));
    await said();
  });

  it('Refused: Manage it here, with no second "couldn\'t take that on" line', async () => {
    claimed();
    const adoptable = { name: 'steward-steward-1', running: true, data_shown: 'a volume' };
    render(<Refused found={[{ kind: 'container', name: 'steward-steward-1', why: 'project' }]} adoptable={adoptable} onAdopted={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: C.ADOPT }));
    await said();
    expect(screen.queryByText(C.ADOPT_FAILED)).toBeNull();
  });

  it('Updating: Try again', async () => {
    claimed({ '/api/update/progress': { phase: 'stuck', error: 'restore', from: '0.2.0', to: '0.3.0', download: [0, 0], lines: [], next_line: null, running: false } });
    render(<Updating pollMs={5} onClose={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Try again' }));
    await said();
  });

  it('Phone: Turn on', async () => {
    claimed({ '/api/phone': { phase: 'off', error: null, login_url: null, tailnet: null, missing: [], address: null, name: null }, '/api/machine-check': GPU });
    render(<Phone pollMs={5} settingsPollMs={5} onClose={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: C.TURN_ON }));
    await said();
  });

  it('AskModel: Use it', async () => {
    claimed({
      '/api/ask/model': { where: null, choices: { docker: true, app: false, scans: true }, have: { sorting: false, scans: false }, error: null, pull: null, changing: null },
      '/api/machine-check': GPU,
    });
    render(<AskModel pollMs={5} onClose={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: C.USE_CARD }));
    await said();
  });

  it('Ask: Add Ask', async () => {
    claimed({ '/api/ask': { phase: 'off', error: null, download: [0, 0], kept: false, key: false, paired: false, code: null, code_seconds: null, key_note: null } });
    render(<Ask pollMs={5} slowPollMs={5} onClose={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add Ask' }));
    await said();
  });

  it('Backups: Restore, with no "couldn\'t restore" line', async () => {
    const run = { stamp: '20261120-030000', made_at: '2026-11-20T03:00', files: 2 };
    claimed({
      '/api/backups/folder': { folder: 'C:\\Backups', suggested: null, kind: 'windows', adopted: false },
      '/api/backups': { folder: 'C:\\Backups', runs: [run], kept: [], can_restore: true },
      '/api/restore/progress': { state: null, error: null, refused: null, kept: null, running: false },
    });
    render(<Backups pollMs={5} now={new Date('2026-11-20T09:00')} onBack={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: "Restore last night's copy" }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Restore' }));
    await said();
    expect(screen.queryByText(C.RESTORE_FAILED)).toBeNull();
  });

  it('Backups: the folder, naming what holds the claim', async () => {
    claimed({
      '/api/backups/folder': { folder: 'C:\\Backups', suggested: 'D:\\Backups', kind: 'windows', adopted: false },
      '/api/backups': { folder: 'C:\\Backups', runs: [], kept: [], can_restore: true },
      '/api/restore/progress': { state: null, error: null, refused: null, kept: null, running: false },
    }, 'update');
    render(<Backups pollMs={5} now={new Date('2026-11-20T09:00')} onBack={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Change' }));
    fireEvent.click(screen.getByRole('button', { name: 'Use this folder' }));
    expect(await screen.findByText(C.busyLine('update'))).toBeInTheDocument();
  });
});

/** The manager while an update or a restore waits to be finished: every change answers 409 unfinished, naming `who`,
 *  and /api/busy says so, until its resume is posted (then the resume holds the claim) and `w.done` says it is over. */
function waiting(who: string, gets: Record<string, unknown> = {}) {
  const w = { done: false, posts: [] as string[] };
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    if (method !== 'GET') {
      w.posts.push(path);
      return path === `/api/${who}/resume` ? json({}, 202) : json({ error: 'unfinished', who }, 409);
    }
    if (path === '/api/busy') {
      const resumed = w.posts.includes(`/api/${who}/resume`);
      return json(w.done ? { who: null, unfinished: null } : { who: resumed ? who : null, unfinished: who });
    }
    return path in gets ? json(gets[path]) : json({}, 404);
  }));
  return w;
}

describe('an update or a restore that waits to be finished', () => {
  it.each(Object.keys(C.UNFINISHED_WHO))('says a %s didn\'t finish, with one button that finishes it', async (who) => {
    const w = waiting(who, { '/api/phone': { phase: 'off', error: null, login_url: null, tailnet: null, missing: [], address: null, name: null }, '/api/machine-check': GPU });
    render(<Phone pollMs={5} settingsPollMs={5} onClose={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: C.TURN_ON }));
    const line = await screen.findByText(C.UNFINISHED_WHO[who]!);
    expect(line).toHaveAttribute('role', 'alert');
    expect(screen.queryByText(/is running/)).toBeNull();
    expect(screen.getAllByRole('button', { name: /^Finish/ })).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: C.FINISH_WHO[who] }));
    await waitFor(() => expect(w.posts).toEqual(['/api/phone/on', `/api/${who}/resume`]));
    expect(await screen.findByText(C.busyLine(who))).toBeInTheDocument();     // its resume runs now
    expect(screen.queryByRole('button', { name: C.FINISH_WHO[who] })).toBeNull();
    w.done = true;
    await waitFor(() => expect(screen.queryByText(C.busyLine(who))).toBeNull());
  });

  it('says the general line, with no button, for a word it has no line for', () => {
    expect(C.unfinishedLine('something new')).toBe(C.BUSY);
    expect(C.unfinishedLine(undefined)).toBe(C.BUSY);
  });

  it('keeps "is running" for a run that holds the claim', () => {
    for (const who of Object.keys(C.UNFINISHED_WHO)) {
      expect(C.unfinishedLine(who)).not.toMatch(/running/);
      expect(C.busyLine(who)).toMatch(/is running/);
    }
  });

  it('Backups: Restore, with no "couldn\'t restore" line', async () => {
    const run = { stamp: '20261120-030000', made_at: '2026-11-20T03:00', files: 2 };
    waiting('update', {
      '/api/backups/folder': { folder: 'C:\\Backups', suggested: null, kind: 'windows', adopted: false },
      '/api/backups': { folder: 'C:\\Backups', runs: [run], kept: [], can_restore: true },
      '/api/restore/progress': { state: null, error: null, refused: null, kept: null, running: false },
    });
    render(<Backups pollMs={5} now={new Date('2026-11-20T09:00')} onBack={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: "Restore last night's copy" }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Restore' }));
    await screen.findByText(C.UNFINISHED_WHO.update!);
    expect(screen.queryByText(C.RESTORE_FAILED)).toBeNull();
  });

  it('Backups: the folder, with no "couldn\'t use that folder" line', async () => {
    waiting('restore', {
      '/api/backups/folder': { folder: 'C:\\Backups', suggested: 'D:\\Backups', kind: 'windows', adopted: false },
      '/api/backups': { folder: 'C:\\Backups', runs: [], kept: [], can_restore: true },
      '/api/restore/progress': { state: null, error: null, refused: null, kept: null, running: false },
    });
    render(<Backups pollMs={5} now={new Date('2026-11-20T09:00')} onBack={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Change' }));
    fireEvent.click(screen.getByRole('button', { name: 'Use this folder' }));
    await screen.findByText(C.UNFINISHED_WHO.restore!);
    expect(screen.queryByText(C.FOLDER_FALLBACK)).toBeNull();
    expect(screen.getByRole('button', { name: C.FINISH_WHO.restore })).toBeInTheDocument();
  });

  it('Refused: Manage it here, with no "couldn\'t take that on" line', async () => {
    waiting('restore');
    const adoptable = { name: 'steward-steward-1', running: true, data_shown: 'a volume' };
    render(<Refused found={[{ kind: 'container', name: 'steward-steward-1', why: 'project' }]} adoptable={adoptable} onAdopted={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: C.ADOPT }));
    await screen.findByText(C.UNFINISHED_WHO.restore!);
    expect(screen.queryByText(C.ADOPT_FAILED)).toBeNull();
  });
});

// The class: a screen that sends a change to the manager shows the busy line. The sites are read from the source, so a
// new one is caught the day it is written.
describe('every change call in the setup window', () => {
  const sources = Object.fromEntries(
    Object.entries(import.meta.glob<string>('/src/manager/screens/*.tsx', { query: '?raw', import: 'default', eager: true }))
      .filter(([path]) => !path.includes('.test.')).map(([path, src]) => [path.split('/').pop()!, src]),
  );
  const files = Object.keys(sources);
  const CHANGE = /method:\s*'(POST|PUT|DELETE)'/;
  // The routes that never take the manager's claim, so never answer busy: reads of the machine, a link, a password,
  // the Claude key, a kept set, a setting and the Ollama app probe.
  const NO_CLAIM = ['/api/ask/model/app-check', '/api/hints', '/api/machine-check', '/api/laptop', '/api/setup-link', '/api/reset-password', '/api/settings',
    '/api/ask/key', '/api/ask/code', '/api/kept/'];

  /** The calls to managerFetch( and to the change function a useChange() hands back, with the text of each. */
  function calls(src: string) {
    const out: { name: string; text: string }[] = [];
    const aliases = ['managerFetch', ...[...src.matchAll(/change:\s*(\w+)/g)].map((m) => m[1]), ...(/\{\s*change,/.test(src) ? ['change'] : [])];
    for (const name of aliases) {
      for (const m of src.matchAll(new RegExp(`\\b${name}(?:<[^(]*?>)?\\(`, 'g'))) {
        let depth = 1; let i = m.index! + m[0].length;
        for (; i < src.length && depth > 0; i++) depth += src[i] === '(' ? 1 : src[i] === ')' ? -1 : 0;
        out.push({ name, text: src.slice(m.index!, i) });
      }
    }
    return out;
  }

  // A screen that tells a refusal for the claim from a failure tells busy and unfinished alike: isHeldBack, never
  // isBusy or isUnfinished alone, and never a line of its own (useChange's line says which, with Finish).
  // Either word in any quotes, and a 409 told by hand from either side of the comparison.
  const BY_HAND = /\bisBusy\(|\bisUnfinished\(|C\.busyLine\(|C\.unfinishedLine\(|(['"`])(busy|unfinished)\1|\bstatus\s*[!=]==?\s*409\b|\b409\s*[!=]==?\s*[\w.?]*\bstatus\b/;
  it.each(files)('%s: a refusal for the claim is told by isHeldBack and said only by useChange', (file) => {
    const src = sources[file]!;
    expect(src).not.toMatch(BY_HAND);
  });

  it.each([
    "e.code === 'busy'", 'e.code === "busy"', 'error === "unfinished"', 'error === `unfinished`', 'isBusy(e)',
    'e.status === 409', 'r.status==409', 'e.status !== 409', '409 === e.status', 'status == 409',
  ])('the guard catches %s', (text) => {
    expect(text).toMatch(BY_HAND);
  });

  it.each(["'busyLine'", 'status === 4090', 'e.status === 404', '"unfinishedLine"', 'C.BUSY'])('the guard leaves %s alone', (text) => {
    expect(text).not.toMatch(BY_HAND);
  });

  it('finds the screens that send changes', () => {
    const sending = files.filter((f) => calls(sources[f]!).some((c) => CHANGE.test(c.text) || c.name !== 'managerFetch'));
    expect(sending.length).toBeGreaterThanOrEqual(10);
  });

  it.each(files)('%s: a change goes through useChange, or is a route that takes no claim', (file) => {
    const src = sources[file]!;
    const raw = calls(src).filter((c) => c.name === 'managerFetch' && CHANGE.test(c.text));
    const named = (p: string, c: { text: string }) => c.text.includes(`'${p}`) || c.text.includes(`\`${p}`);
    const unhandled = raw.filter((c) => !NO_CLAIM.some((p) => named(p, c)));
    expect(unhandled.map((c) => c.text)).toEqual([]);
    if (calls(src).some((c) => c.name !== 'managerFetch')) {
      expect(src).toMatch(/\{\s*change(?::\s*\w+)?,\s*busyLine(?:,\s*finishButton)?\s*\}\s*=\s*useChange\([^)]*\)/);   // the hook's pair, and
      expect(src.match(/\{busyLine\}/g)?.length ?? 0).toBeGreaterThan(0);                    // the line is rendered
    }
  });
});

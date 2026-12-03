import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ErrorCode, Progress, StepState } from '../api';
import { ERRORS, WHAT_STEWARD_SAID } from '../copy';
import { Starting } from './Starting';

afterEach(() => vi.unstubAllGlobals());

const progress = (states: [StepState, StepState, StepState], extra: Partial<Progress> = {}, bytes: [number, number] = [0, 0]): Progress => ({
  steps: [
    { id: 'download', state: states[0], done_bytes: bytes[0], total_bytes: bytes[1] },
    { id: 'check', state: states[1], done_bytes: 0, total_bytes: 0 },
    { id: 'start', state: states[2], done_bytes: 0, total_bytes: 0 },
  ],
  error: null, finished: false, stopped: false, ...extra,
});
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
type Other = (path: string, init?: RequestInit) => Response | undefined;

// Answers /api/progress from a script, the last answer repeating; everything else from `other`, else `{}`.
// The script moves on at every poll, so a test that checks a passing state (one a later answer replaces) serves
// that state alone and moves on with `answers()` after the check.
function script(answers: Progress[], other: Other = () => undefined) {
  let i = 0;
  let current = other;
  const f = vi.fn(async (path: string, init?: RequestInit) => {
    if (path === '/api/progress') return json(answers[Math.min(i++, answers.length - 1)]);
    return current(path, init) ?? json({});
  });
  vi.stubGlobal('fetch', f);
  return Object.assign(f, { answers: (a: Progress[]) => { answers = a; i = 0; }, other: (o: Other) => { current = o; } });
}
const show = (props: Partial<React.ComponentProps<typeof Starting>> = {}) =>
  render(<Starting pollMs={5} holdMs={5} onDone={() => {}} onExisting={() => {}} {...props} />);
const lines = () => screen.getAllByRole('listitem').map((li) => li.textContent);
const called = (f: { mock: { calls: unknown[][] } }, path: string) => f.mock.calls.filter(([p]) => p === path).length;

describe('Starting Steward', () => {
  it('shows each line as it finishes and keeps it', async () => {
    script([
      progress(['running', 'waiting', 'waiting'], {}, [40e6, 130e6]),
      progress(['done', 'running', 'waiting'], {}, [130e6, 130e6]),
      progress(['done', 'done', 'running'], {}, [130e6, 130e6]),
      progress(['done', 'done', 'done'], { finished: true }, [130e6, 130e6]),
    ]);
    show({ onDone: () => {}, holdMs: 100000 });
    expect(screen.getByText('Step 1 of 6')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: 'Starting Steward' })).toBeInTheDocument();
    expect(await screen.findByText('Downloading, 40 of 130 MB')).toBeInTheDocument();
    expect(await screen.findByText('Checking the signature')).toBeInTheDocument();
    expect(screen.getByText('Downloaded, 130 MB')).toBeInTheDocument();
    expect(await screen.findByText('Starting up')).toBeInTheDocument();
    expect(screen.getByText("Checked: signed by Steward's release build")).toBeInTheDocument();
    expect(await screen.findByText('Started')).toBeInTheDocument();
    expect(lines()).toEqual(['Downloaded, 130 MB', "Checked: signed by Steward's release build", 'Started']);
    expect(screen.getByText('Takes about a minute the first time.')).toBeInTheDocument();
  });

  it('says where backups go once Steward has started, or why the folder could not be used', async () => {
    const done = progress(['done', 'done', 'done'], { finished: true }, [1e6, 1e6]);
    script([{ ...done, backups: { folder: 'C:\\Users\\alex\\Documents\\Steward backups', problem: null } }]);
    show({ holdMs: 100000 });
    expect(await screen.findByText('Backups go to C:\\Users\\alex\\Documents\\Steward backups.')).toBeInTheDocument();
  });

  it('keeps the copies inside Docker, with the reason, when the folder could not be used', async () => {
    const done = progress(['done', 'done', 'done'], { finished: true }, [1e6, 1e6]);
    script([{ ...done, backups: { folder: null, problem: 'unwritable' } }]);
    show({ holdMs: 100000 });
    expect(await screen.findByText("Copies are kept inside Docker for now. Steward can't write to that folder.")).toBeInTheDocument();
  });

  it.each([
    ['command_prompt', "The line was pasted into Command Prompt, which couldn't say where your Documents folder is."],
    ['no_documents', "The line didn't say where your Documents folder is."],
    ['unreachable', "Docker can't reach that folder."],
    ['unwritable', "Steward can't write to that folder."],
    ['linux', ''],
  ])('says copies are inside Docker and why for %s, with Choose a folder', async (problem, why) => {
    const done = progress(['done', 'done', 'done'], { finished: true }, [1e6, 1e6]);
    script([{ ...done, backups: { folder: null, problem } }]);
    const choose = vi.fn();
    show({ holdMs: 100000, onChooseFolder: choose });
    expect(await screen.findByText(`Copies are kept inside Docker for now.${why ? ` ${why}` : ''}`)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Choose a folder' }));
    expect(choose).toHaveBeenCalledTimes(1);
  });

  it('says the backup line even when the start failed after the folder step', async () => {
    script([progress(['done', 'done', 'failed'], { error: 'no_answer', finished: true, backups: { folder: 'D:\\Steward backups', problem: null } }, [1e6, 1e6])],
      (path) => (path === '/api/steward-log' ? json({ lines: [] }) : undefined));
    show({ holdMs: 100000 });
    expect(await screen.findByText('Backups go to D:\\Steward backups.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Choose a folder' })).toBeNull();
  });

  it.each([
    ['disk_full', 'This computer ran out of disk space during the download. Free some space, then try again.'],
    ['unchecked', "Steward couldn't check the download's signature just now, so it was removed and nothing was started. Check this computer's connection, then try again."],
    ['offline', "Steward couldn't reach ghcr.io, where it downloads from. Check this computer's connection. A work network that filters downloads can block it; a home one works."],
    ['port_taken', 'Something else on this computer is using port 8420, which Steward answers on. Close that program, or restart the computer, then try again.'],
    ['not_signed', "The download didn't match Steward's release signature, so it was removed and nothing was started."],
  ])('says the words for %s, and never calls a full disk a network problem', async (code, text) => {
    script([progress(['done', 'failed', 'waiting'], { error: code as ErrorCode, finished: true })], () => json({ lines: [] }));
    show();
    expect(await screen.findByRole('alert')).toHaveTextContent(text);
    if (code === 'disk_full') expect(screen.getByRole('alert')).not.toHaveTextContent(/connection|network/);
  });

  it('says nothing of backups while Steward is still starting, or when no folder was tried', async () => {
    script([progress(['done', 'done', 'running'], {}, [1e6, 1e6])]);
    show({ holdMs: 100000 });
    await screen.findByText('Starting up');
    expect(screen.queryByText(/Backups go to|kept inside Docker/)).toBeNull();
  });

  it('lights the window once Steward has started, and not before', async () => {
    // The script holds at 'running' until the dark window is checked, so no poll can light it first.
    const f = script([progress(['done', 'done', 'running'], {}, [1e6, 1e6])]);
    const { container } = show({ holdMs: 100000 });
    await screen.findByText('Starting up');
    expect(container.querySelector('.scene__window')).toHaveAttribute('data-light', 'dark');
    f.answers([progress(['done', 'done', 'done'], { finished: true }, [1e6, 1e6])]);
    await screen.findByText('Started');
    expect(container.querySelector('.scene__window')).toHaveAttribute('data-light', 'warming');
  });

  it('says Downloaded with no size when Steward starts from what an earlier start downloaded', async () => {
    script([progress(['done', 'done', 'running'])]);
    show();
    await screen.findByText('Starting up');
    expect(lines()).toEqual(['Downloaded', "Checked: signed by Steward's release build", 'Starting up']);
  });

  it('moves on after Started', async () => {
    script([progress(['done', 'done', 'done'], { finished: true }, [1e6, 1e6])]);
    const done = vi.fn();
    show({ onDone: done });
    await vi.waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  });

  it.each(Object.keys(ERRORS) as Exclude<ErrorCode, 'existing'>[])('says the words for %s, with Try again', async (code) => {
    const f = script([progress(['done', 'failed', 'waiting'], { error: code, finished: true })], () => json({ lines: [] }));
    show();
    expect(await screen.findByText(ERRORS[code])).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Stop Steward' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await vi.waitFor(() => expect(called(f, '/api/start')).toBe(1));
  });

  it('does not move on when a step failed', async () => {
    const done = vi.fn();
    const f = script([progress(['done', 'done', 'failed'], { error: 'compose', finished: true })], () => json({ lines: [] }));
    show({ onDone: done });
    await screen.findByText(ERRORS.compose);
    await vi.waitFor(() => expect(called(f, '/api/steward-log')).toBe(1));
    expect(done).not.toHaveBeenCalled();
  });

  it('shows what Steward said after no answer', async () => {
    script([progress(['done', 'done', 'failed'], { error: 'no_answer', finished: true })],
      (path) => (path === '/api/steward-log' ? json({ lines: ['INFO starting', 'ERROR no vault'] }) : undefined));
    show();
    const summary = await screen.findByText(WHAT_STEWARD_SAID);
    expect(summary.closest('details')).not.toBeNull();
    expect(await screen.findByText(/ERROR no vault/)).toBeInTheDocument();
  });

  it('asks for no log after an error that has none', async () => {
    const f = script([progress(['running', 'waiting', 'waiting'], { error: 'offline', finished: true })]);
    show();
    await screen.findByText(ERRORS.offline);
    expect(called(f, '/api/steward-log')).toBe(0);
    expect(screen.queryByText(WHAT_STEWARD_SAID)).toBeNull();
  });

  it('sends the app to the refusal when something else is there', async () => {
    const existing = vi.fn();
    script([progress(['waiting', 'waiting', 'waiting'], { error: 'existing', finished: true })]);
    show({ onExisting: existing });
    await vi.waitFor(() => expect(existing).toHaveBeenCalledTimes(1));
  });

  it('Stop Steward stops it and offers Start again', async () => {
    const f = script([progress(['done', 'done', 'running'], {}, [130e6, 130e6])]);
    show({ holdMs: 100000 });
    await screen.findByText('Starting up');
    f.answers([progress(['done', 'done', 'waiting'], { finished: true, stopped: true }, [130e6, 130e6])]);
    fireEvent.click(screen.getByRole('button', { name: 'Stop Steward' }));
    expect(await screen.findByText('Steward is stopped.')).toBeInTheDocument();
    expect(called(f, '/api/stop')).toBe(1);
    expect(screen.getByText('Downloaded, 130 MB')).toBeInTheDocument();
    expect(screen.queryByText('Starting up')).toBeNull();
    f.answers([progress(['running', 'waiting', 'waiting'], {}, [1e6, 130e6])]);
    fireEvent.click(screen.getByRole('button', { name: 'Start again' }));
    await vi.waitFor(() => expect(called(f, '/api/start')).toBe(1));
    expect(await screen.findByText('Downloading, 1 of 130 MB')).toBeInTheDocument();
    expect(screen.queryByText('Steward is stopped.')).toBeNull();
  });

  it('Stop Steward after Started stops the move on', async () => {
    const done = vi.fn();
    const f = script([progress(['done', 'done', 'done'], { finished: true }, [130e6, 130e6])]);
    show({ onDone: done, holdMs: 100000 });
    await screen.findByText('Started');
    f.answers([progress(['done', 'done', 'done'], { finished: true, stopped: true }, [130e6, 130e6])]);
    fireEvent.click(screen.getByRole('button', { name: 'Stop Steward' }));
    expect(await screen.findByText('Steward is stopped.')).toBeInTheDocument();
    expect(done).not.toHaveBeenCalled();
  });
});

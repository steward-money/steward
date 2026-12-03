import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { UpdateProgress } from '../api';
import { Updating } from './Updating';

const idle: UpdateProgress = { phase: 'checking', error: null, from: '0.2.0', to: '0.3.0', download: [0, 0], lines: [], next_line: null, running: true };
const NEXT = 'curl -fsSL https://stewardmoney.app/setup | bash -s -- v0.3.0';
/** The manager answers each poll with the next of these, then the last again. */
function answers(...list: Partial<UpdateProgress>[]) {
  let n = 0;
  const f = vi.fn(async (_path: string, _init?: RequestInit) => new Response(JSON.stringify({ ...idle, ...list[Math.min(n++, list.length - 1)] }), { status: 200 }));
  vi.stubGlobal('fetch', f);
  return f;
}
afterEach(() => vi.unstubAllGlobals());

describe('Updating Steward', () => {
  it('keeps each line once it is done, then gives the next line with a copy button', async () => {
    answers(
      { phase: 'downloading', download: [10_000_000, 130_000_000] },
      { phase: 'backing_up', download: [130_000_000, 130_000_000] },
      { phase: 'done', next_line: NEXT, running: false },
    );
    render(<Updating pollMs={5} onClose={() => {}} />);
    expect(screen.getByRole('heading', { level: 1, name: 'Updating Steward' })).toBeInTheDocument();
    expect(screen.getByText('Keep this window open until it finishes.')).toBeInTheDocument();
    expect(await screen.findByText('Next time, start setup with this line:')).toBeInTheDocument();
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      "Checked: signed by Steward's release build", 'Downloaded, 130 MB', 'Backed up your books',
      'Moving your books to the new version', 'Started Steward 0.3.0']);
    expect(screen.getByText(NEXT).tagName).toBe('CODE');
    expect(screen.getByRole('button', { name: 'Copy the line' })).toBeInTheDocument();
    expect(screen.queryByText('Keep this window open until it finishes.')).toBeNull();
  });

  it.each([
    ['unchecked', "Steward couldn't check the new version's signature just now, so nothing changed. Try again later."],
    ['disk_full', 'This computer ran out of disk space during the download. Nothing changed.'],
    ['skipped', "One book couldn't be backed up, so Steward wasn't updated."],
    ['offline', "Steward couldn't reach ghcr.io. Nothing changed."],
  ])('says nothing changed for %s', async (error, text) => {
    answers({ phase: 'abandoned', error: error as UpdateProgress['error'], running: false });
    render(<Updating pollMs={5} onClose={() => {}} />);
    expect(await screen.findByRole('alert')).toHaveTextContent(text);
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    expect(screen.queryByText('Started Steward 0.3.0')).toBeNull();
  });

  it('points an old window at the release notes when a signature did not match', async () => {
    answers({ phase: 'abandoned', error: 'not_signed', running: false });
    render(<Updating pollMs={5} onClose={() => {}} />);
    expect(await screen.findByRole('alert')).toHaveTextContent(
      "The new version didn't match Steward's release signature, so nothing changed. If this setup window is many months old, paste the newest line from Steward's release notes and try again.");
    expect(screen.getByRole('link', { name: "Steward's release notes" })).toHaveAttribute('href', 'https://github.com/steward-money/steward/releases/latest');
  });

  it('says it is back on the old version after a rollback, with what Steward said', async () => {
    answers({ phase: 'rolled_back', error: 'no_answer', running: false, lines: ['starting', 'database is locked'] });
    render(<Updating pollMs={5} onClose={() => {}} />);
    expect(await screen.findByRole('alert')).toHaveTextContent("The update didn't work, so Steward is back on 0.2.0 with your books as they were.");
    fireEvent.click(screen.getByText('What Steward said'));
    expect(screen.getByText(/database is locked/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
  });

  it('offers Try again when it could not put everything back', async () => {
    const f = answers({ phase: 'stuck', error: 'restore', running: false, lines: ['no'] });
    render(<Updating pollMs={5} onClose={() => {}} />);
    expect(await screen.findByRole('alert')).toHaveTextContent("Steward couldn't put everything back by itself. Your books from before the update are in the backup folder.");
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await vi.waitFor(() => expect(f.mock.calls.some((c) => c[0] === '/api/update/resume' && c[1]?.method === 'POST')).toBe(true));
  });

  it('goes back to Steward from the end of any update', async () => {
    answers({ phase: 'abandoned', error: 'backup', running: false });
    const close = vi.fn();
    render(<Updating pollMs={5} onClose={close} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Back to Steward' }));
    expect(close).toHaveBeenCalledTimes(1);
  });

  it("says the previous version's images were removed, only when some were", async () => {
    answers({ phase: 'done', next_line: NEXT, running: false, pruned: 2 });
    const { unmount } = render(<Updating pollMs={5} onClose={() => {}} />);
    expect(await screen.findByText("Removed the previous version's images.")).toBeInTheDocument();
    unmount();
    answers({ phase: 'done', next_line: NEXT, running: false, pruned: 0 });
    render(<Updating pollMs={5} onClose={() => {}} />);
    expect(await screen.findByText('Next time, start setup with this line:')).toBeInTheDocument();
    expect(screen.queryByText("Removed the previous version's images.")).toBeNull();
  });

  it('says the window updated too and offers no line when it was replaced', async () => {
    answers({ phase: 'done', next_line: NEXT, running: false, window: 'replaced' });
    render(<Updating pollMs={5} onClose={() => {}} />);
    expect(await screen.findByText("This setup window updated too, and closes in two minutes, or when whatever is still going here ends. After that, press the play button beside steward-manager in Docker Desktop to open the new one. If Docker says port 8425 is already allocated, this one hasn't closed yet, so wait a moment and press play again.")).toBeInTheDocument();
    expect(screen.queryByText(NEXT)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Copy the line' })).toBeNull();
  });

  it('offers the pinned line when the window could not replace itself', async () => {
    answers({ phase: 'done', next_line: NEXT, running: false, window: 'kept' });
    render(<Updating pollMs={5} onClose={() => {}} />);
    expect(await screen.findByText('Next time, start setup with this line:')).toBeInTheDocument();
    expect(screen.getByText(NEXT)).toBeInTheDocument();
  });
});

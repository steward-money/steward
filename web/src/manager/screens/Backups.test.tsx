import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { BackupFolder, BackupsView, RestoreProgress } from '../api';
import { ASK_ERRORS, FOLDER_ERRORS, RESTORE_REFUSED } from '../copy';
import { LiveRegions } from '../../ui/Live';
import { Backups } from './Backups';

const NOW = new Date('2026-11-20T09:00');
const FOLDER: BackupFolder = { folder: 'C:\\Users\\alex\\Documents\\Steward backups', suggested: 'C:\\Users\\alex\\Documents\\Steward backups', kind: 'windows', adopted: false };
const VIEW: BackupsView = {
  folder: FOLDER.folder, can_restore: true,
  runs: [{ stamp: '20261120-030000', made_at: '2026-11-20T03:00', files: 2 }, { stamp: '20261118-030000', made_at: '2026-11-18T03:00', files: 2 }],
  kept: [{ id: '20261119-101500', made_at: '2026-11-19T10:15', restored: 'stamp:20261117-030000' }],
};
const idle: RestoreProgress = { state: null, error: null, refused: null, kept: null, running: false };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

type Routes = Record<string, (init?: RequestInit) => Response>;
/** Answers each "METHOD path" from `routes`; the restore progress answers from `progress`, one at a time, the last repeating. */
function world(routes: Routes = {}, progress: Partial<RestoreProgress>[] = [{}], view: BackupsView = VIEW, folder: BackupFolder = FOLDER) {
  let n = 0;
  const f = vi.fn(async (path: string, init?: RequestInit) => {
    const key = `${init?.method ?? 'GET'} ${path}`;
    if (routes[key]) return routes[key](init);
    if (key === 'GET /api/backups/folder') return json(folder);
    if (key === 'GET /api/backups') return json(view);
    if (key === 'GET /api/restore/progress') return json({ ...idle, ...progress[Math.min(n++, progress.length - 1)] });
    return json({});
  });
  vi.stubGlobal('fetch', f);
  return f;
}
const show = () => render(<Backups pollMs={5} now={NOW} onBack={() => {}} />);
const sent = (f: { mock: { calls: unknown[][] } }, key: string) =>
  f.mock.calls.filter(([p, i]) => `${(i as RequestInit | undefined)?.method ?? 'GET'} ${p}` === key).map(([, i]) => (i as RequestInit | undefined)?.body);
afterEach(() => vi.unstubAllGlobals());

describe('Backups', () => {
  it('says where copies go, that they are encrypted, and that OneDrive can sync the folder', async () => {
    world({}, [{}], VIEW, { ...FOLDER, folder: 'C:\\Users\\alex\\OneDrive\\Steward backups' });
    show();
    expect(await screen.findByText('Copies go to C:\\Users\\alex\\OneDrive\\Steward backups.')).toBeInTheDocument();
    expect(screen.getByText(/Copies are encrypted, and none holds the key\./)).toHaveTextContent('OneDrive can sync this folder.');
  });

  it('says a folder on this computer needs a second copy, and says nothing more for a synced one', async () => {
    world({}, [{}], VIEW, { ...FOLDER, folder: 'D:\\Steward backups' });
    const first = show();
    expect(await screen.findByText('This folder is on this computer. Keep a copy somewhere else too.')).toBeInTheDocument();
    first.unmount();
    for (const name of ['Dropbox', 'Google Drive', 'iCloud Drive', 'OneDrive']) {
      world({}, [{}], VIEW, { ...FOLDER, folder: `C:\\Users\\alex\\${name}\\Steward backups` });
      const r = show();
      await screen.findByText(/Copies go to/);
      expect(screen.queryByText(/Keep a copy somewhere else/)).toBeNull();
      r.unmount();
    }
  });

  it('says nothing of OneDrive for another folder, and says the copies are inside Docker with no folder', async () => {
    world({}, [{}], VIEW, { ...FOLDER, folder: null });
    show();
    expect(await screen.findByText('Copies are kept inside Docker for now.')).toBeInTheDocument();
    expect(screen.queryByText(/OneDrive/)).toBeNull();
  });

  it('changes the folder, says Steward restarts and that old copies stay', async () => {
    const f = world({ 'PUT /api/backups/folder': () => json({ folder: 'D:\\Backups' }) });
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Change' }));
    const box = screen.getByRole('textbox', { name: 'Folder' });
    expect(box).toHaveValue(FOLDER.suggested);
    expect(screen.getByText('Steward restarts for a moment.')).toBeInTheDocument();
    fireEvent.change(box, { target: { value: 'D:\\Backups' } });
    fireEvent.click(screen.getByRole('button', { name: 'Use this folder' }));
    expect(await screen.findByText('Copies go to D:\\Backups.')).toBeInTheDocument();
    expect(screen.getByText('Copies already in the old folder stay there.')).toBeInTheDocument();
    expect(sent(f, 'PUT /api/backups/folder')).toEqual([JSON.stringify({ path: 'D:\\Backups' })]);
    expect(screen.queryByRole('textbox', { name: 'Folder' })).toBeNull();
  });

  // The last three are Start's words for why it made no folder; the folder field is never refused for them.
  it('has words for a folder it cannot prove is outside Docker, after a paste into Command Prompt', () => {
    expect(FOLDER_ERRORS.unproven).toBe("The line was pasted into Command Prompt, so Steward can't tell where this computer's folders are. Paste the line into PowerShell instead, or choose a folder on a drive this computer has, such as one that starts with C:\\.");
  });

  it('has words for a folder where the setup window keeps its own files', () => {
    expect(FOLDER_ERRORS.window).toBe("Steward's setup window keeps its own files at /state, so a folder there can't be used. Choose another folder.");
  });

  it.each(Object.keys(FOLDER_ERRORS).filter((c) => !['command_prompt', 'no_documents', 'linux'].includes(c)))('shows the %s refusal on the field', async (code) => {
    world({ 'PUT /api/backups/folder': () => json({ error: code }, code === 'unreachable' ? 422 : 422) });
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Change' }));
    fireEvent.click(screen.getByRole('button', { name: 'Use this folder' }));
    const message = FOLDER_ERRORS[code as keyof typeof FOLDER_ERRORS];
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Folder' })).toHaveAccessibleDescription(message);
  });

  it('says so on the field when another change to the install is going', async () => {
    world({ 'PUT /api/backups/folder': () => json({ error: 'busy' }, 409) });
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Change' }));
    fireEvent.click(screen.getByRole('button', { name: 'Use this folder' }));
    expect(await screen.findByText(ASK_ERRORS.busy)).toBeInTheDocument();
  });

  it("restores last night's copy after the confirm and leaves a line with Undo", async () => {
    const f = world({ 'POST /api/restore': () => json({}, 202) }, [{}, { state: 'done', kept: '20261120-090500' }]);
    show();
    fireEvent.click(await screen.findByRole('button', { name: "Restore last night's copy" }));
    const sheet = await screen.findByRole('dialog');
    expect(within(sheet).getByText('Steward stops for a minute and puts back your books from last night. Your books as they are now are kept, so you can undo this.')).toBeInTheDocument();
    expect(sent(f, 'POST /api/restore')).toEqual([]);
    fireEvent.click(within(sheet).getByRole('button', { name: 'Restore' }));
    expect(await screen.findByText(/Put back your books from last night\./)).toBeInTheDocument();
    expect(sent(f, 'POST /api/restore')).toEqual([JSON.stringify({ stamp: '20261120-030000' })]);
    expect(screen.getByRole('button', { name: 'Undo' })).toBeInTheDocument();
  });

  it('shows Putting back your books while it runs', async () => {
    world({ 'POST /api/restore': () => json({}, 202) }, [{}, { state: 'restoring', running: true }]);
    show();
    fireEvent.click(await screen.findByRole('button', { name: "Restore last night's copy" }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Restore' }));
    expect(await screen.findByText('Putting back your books')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: "Restore last night's copy" })).toBeNull();
  });

  it("says the restore line through the page's polite region as it runs and when it is done, and isn't a live region itself", async () => {
    let progress: Partial<RestoreProgress> = {};
    world({
      'POST /api/restore': () => { progress = { state: 'restoring', running: true }; return json({}, 202); },
      'GET /api/restore/progress': () => json({ ...idle, ...progress }),
    });
    render(<LiveRegions><Backups pollMs={5} now={NOW} onBack={() => {}} /></LiveRegions>);
    fireEvent.click(await screen.findByRole('button', { name: "Restore last night's copy" }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Restore' }));
    const line = await screen.findByText('Putting back your books', { selector: '.manager-line' });
    await vi.waitFor(() => expect(screen.getByTestId('live-said')).toHaveTextContent('Putting back your books'));
    expect(line.closest('[aria-live]')).toBeNull();
    progress = { state: 'done', kept: '20261120-090500' };
    await vi.waitFor(() => expect(screen.getByTestId('live-said')).toHaveTextContent('Put back your books from last night. Undo'));
  });

  it('lists the other copies with their dates under Choose another copy', async () => {
    const f = world({ 'POST /api/restore': () => json({}, 202) });
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Choose another copy' }));
    fireEvent.click(screen.getByRole('button', { name: 'Restore the copy from Wednesday at 3:00' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Restore' }));
    await vi.waitFor(() => expect(sent(f, 'POST /api/restore')).toEqual([JSON.stringify({ stamp: '20261118-030000' })]));
  });

  it('Undo puts back the kept books', async () => {
    const f = world({ 'POST /api/restore': () => json({}, 202) },
      [{}, { state: 'done', kept: '20261120-090500' }, { state: 'done', kept: '20261120-090900' }],
      { ...VIEW, kept: [...VIEW.kept, { id: '20261120-090500', made_at: '2026-11-20T09:05', restored: 'stamp:20261120-030000' }] });
    show();
    fireEvent.click(await screen.findByRole('button', { name: "Restore last night's copy" }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Restore' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Undo' }));
    await vi.waitFor(() => expect(sent(f, 'POST /api/restore')).toEqual([
      JSON.stringify({ stamp: '20261120-030000' }), JSON.stringify({ kept: '20261120-090500' })]));
    expect(await screen.findByText(/Put back your books from just before the restore\./)).toBeInTheDocument();
  });

  it('removes a kept set only after the confirm, and leaves a line', async () => {
    const f = world({ 'DELETE /api/kept/20261119-101500': () => json({ removed: '20261119-101500' }) });
    show();
    expect(await screen.findByText('Your books as they were Thursday at 10:15')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Remove your books from Thursday at 10:15' }));
    const sheet = await screen.findByRole('dialog');
    expect(within(sheet).getByText("Remove these for good? This can't be undone.")).toBeInTheDocument();
    expect(sent(f, 'DELETE /api/kept/20261119-101500')).toEqual([]);
    fireEvent.click(within(sheet).getByRole('button', { name: 'Remove' }));
    expect(await screen.findByText('Removed your books from Thursday at 10:15.')).toBeInTheDocument();
    expect(sent(f, 'DELETE /api/kept/20261119-101500')).toHaveLength(1);
  });

  it("lists an update's leftover copy under its own heading, never as a restore's kept set", async () => {
    const copy = { id: '20261119-120000', made_at: '2026-11-19T12:00', restored: 'copy' };
    world({}, [{}], { ...VIEW, kept: [copy] });
    show();
    const section = (await screen.findByRole('heading', { name: 'Kept from before an update' })).closest('section')!;
    expect(within(section).getByText('A copy an update made Thursday at 12:00, before anyone had an account')).toBeInTheDocument();
    expect(within(section).getByRole('button', { name: 'Remove the copy from Thursday at 12:00' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Kept from before a restore' })).toBeNull();
    expect(screen.queryByText(/Your books as they were/)).toBeNull();
  });

  it("offers only Remove for an update's copy: putting an empty install back over the books is never offered", async () => {
    const copy = { id: '20261119-120000', made_at: '2026-11-19T12:00', restored: 'copy' };
    const f = world({ 'DELETE /api/kept/20261119-120000': () => json({ removed: '20261119-120000' }) }, [{}], { ...VIEW, kept: [copy, ...VIEW.kept] });
    show();
    const update = (await screen.findByRole('heading', { name: 'Kept from before an update' })).closest('section')!;
    expect(within(update).getAllByRole('button').map((b) => b.getAttribute('aria-label') ?? b.textContent)).toEqual(['Remove the copy from Thursday at 12:00']);
    const restore = screen.getByRole('heading', { name: 'Kept from before a restore' }).closest('section')!;
    expect(within(restore).getAllByRole('button').map((b) => b.getAttribute('aria-label') ?? b.textContent)).toEqual(['Put these back', 'Remove your books from Thursday at 10:15']);
    fireEvent.click(within(update).getByRole('button', { name: 'Remove the copy from Thursday at 12:00' }));
    const sheet = await screen.findByRole('dialog', { name: 'Remove the copy from Thursday at 12:00?' });
    expect(within(sheet).getByText("Remove it for good? This can't be undone.")).toBeInTheDocument();
    expect(sent(f, 'DELETE /api/kept/20261119-120000')).toEqual([]);
    fireEvent.click(within(sheet).getByRole('button', { name: 'Remove' }));
    expect(await screen.findByText('Removed the copy from Thursday at 12:00.')).toBeInTheDocument();
    expect(sent(f, 'DELETE /api/kept/20261119-120000')).toHaveLength(1);
    expect(sent(f, 'POST /api/restore')).toEqual([]);
  });

  it('lists both kinds, each under its heading', async () => {
    const copy = { id: '20261119-120000', made_at: '2026-11-19T12:00', restored: 'copy' };
    world({}, [{}], { ...VIEW, kept: [copy, ...VIEW.kept] });
    show();
    const restore = (await screen.findByRole('heading', { name: 'Kept from before a restore' })).closest('section')!;
    expect(within(restore).getByText('Your books as they were Thursday at 10:15')).toBeInTheDocument();
    expect(within(restore).queryByText('Your books as they were Thursday at 12:00')).toBeNull();
    const update = screen.getByRole('heading', { name: 'Kept from before an update' }).closest('section')!;
    expect(within(update).getByText('A copy an update made Thursday at 12:00, before anyone had an account')).toBeInTheDocument();
  });

  it('puts back a kept set from its line', async () => {
    const f = world({ 'POST /api/restore': () => json({}, 202) });
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Put these back' }));
    await vi.waitFor(() => expect(sent(f, 'POST /api/restore')).toEqual([JSON.stringify({ kept: '20261119-101500' })]));
  });

  it.each(Object.keys(RESTORE_REFUSED))('says %s and that nothing changed', async (code) => {
    world({ 'POST /api/restore': () => json({}, 202) }, [{}, { state: 'failed', error: 'refused', refused: code }]);
    show();
    fireEvent.click(await screen.findByRole('button', { name: "Restore last night's copy" }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Restore' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(RESTORE_REFUSED[code]);
  });

  it('says there are no copies yet when the folder has none', async () => {
    world({}, [{}], { ...VIEW, runs: [] });
    show();
    expect(await screen.findByText('There are no copies in this folder yet.')).toBeInTheDocument();
  });

  it('tells an adopted install that its compose file decides the folder, with no Change', async () => {
    world({}, [{}], VIEW, { ...FOLDER, adopted: true });
    show();
    expect(await screen.findByText(/This install's compose file decides where copies go\./)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'How to change it' })).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.queryByRole('button', { name: 'Change' })).toBeNull();
  });

  it("says plainly that a restore this window can't finish failed, and how to finish it", async () => {
    world({}, [{ state: 'restoring', running: true }, { state: 'failed', error: 'cant_finish' }]);
    show();
    expect(await screen.findByRole('alert')).toHaveTextContent(
      "The restore didn't finish, and this window can't finish it. Run steward restore --resume to finish it.");
  });

  it('follows a restore that is already running when it opens', async () => {
    world({}, [{ state: 'restoring', running: true }]);
    show();
    expect(await screen.findByText('Putting back your books')).toBeInTheDocument();
  });
});

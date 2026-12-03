import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { RestoreFromView, RestoreNewStatus } from '../api';
import * as C from '../copy';
import { RestoreNew } from './RestoreNew';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const FOLDER = 'C:\\Users\\Sam\\Documents\\Steward backups';
const LINK = 'http://localhost:8420/setup?from=manager&restore=1#abc';
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

const status = (over: Partial<RestoreNewStatus> = {}): RestoreNewStatus =>
  ({ people: false, state: 'none', refused: null, folder: true, runs: 2, newest: '2026-11-20T03:00:00', journal: false, ...over });
const view = (over: Partial<RestoreFromView> = {}): RestoreFromView =>
  ({ folder: FOLDER, suggested: FOLDER, kind: 'windows', can: true, why: null, status: status(), running: true, ...over });
const NONE_BOUND = view({ folder: null, status: status({ folder: false, runs: 0, newest: null }) });
const BOUND_TWO_RUNS = view();
const WAITING = view({ status: status({ state: 'waiting' }) });
const DONE = view({ can: false, why: 'has_account', status: status({ state: 'done', people: true }) });

type Call = { path: string; method: string; body: string | null };
/** The manager: GET /api/restore-from answers each of `views` in turn, then the last one again. */
function stub(views: RestoreFromView[], over: Record<string, (init?: RequestInit) => Response> = {}) {
  const calls: Call[] = [];
  let i = 0;
  const f = vi.fn(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    calls.push({ path, method, body: (init?.body as string | undefined) ?? null });
    const key = `${method} ${path}`;
    if (key in over) return over[key]!(init);
    if (key === 'GET /api/restore-from') return json(views[Math.min(i++, views.length - 1)]);
    if (key === 'PUT /api/restore-from') return json({ folder: FOLDER });
    if (key === 'POST /api/restore-from/link') return json({ link: LINK });
    if (key === 'GET /api/busy') return json({ who: null });
    return json({}, 202);
  });
  vi.stubGlobal('fetch', f);
  return { f, calls };
}
const show = (onClose = vi.fn()) => { render(<RestoreNew onClose={onClose} pollMs={5} />); return onClose; };
const canReadLine = C.canRead(FOLDER);

describe('Restore from a backup', () => {
  it('says phone access and Ask are set up again here, once the books are back', async () => {
    stub([DONE]);
    show();
    expect(await screen.findByText(C.BOOKS_BACK)).toBeInTheDocument();
    expect(screen.getByText('Phone access and Ask are set up again on this computer, from here.')).toBeInTheDocument();
  });

  it('choose the folder, then the key button opens Steward on restore, then the lines follow the restore to done', async () => {
    const { calls } = stub([NONE_BOUND, BOUND_TWO_RUNS, WAITING, DONE]);
    const opened = vi.spyOn(window, 'open').mockReturnValue(null);
    show();
    expect(await screen.findByRole('heading', { level: 1, name: C.RESTORE_HEADING })).toBeInTheDocument();
    expect(screen.getByText(C.RESTORE_LEDE)).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: C.USE_FOLDER }));
    expect(await screen.findByText(canReadLine)).toBeInTheDocument();
    expect(screen.getByText(/^2 backups, the newest from /)).toBeInTheDocument();
    expect(screen.getByText(C.KEY_GOES_TO_STEWARD)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: C.ENTER_KEY }));
    await vi.waitFor(() => expect(opened).toHaveBeenCalledWith(LINK, '_blank', 'noopener'));
    expect(await screen.findByText(C.BOOKS_BACK)).toBeInTheDocument();
    expect(screen.getByText(C.EMPTY_REPLACED)).toBeInTheDocument();
    expect(screen.getByText(C.OPENED, { exact: false })).toBeInTheDocument();       // every line stayed
    expect(screen.getByText(canReadLine)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: C.OPEN_STEWARD })).toHaveAttribute('href', C.STEWARD_URL);
    expect(calls.every((c) => !/key/i.test(c.body ?? ''))).toBe(true);        // the window sends no key, ever
    expect(JSON.parse(calls.find((c) => c.method === 'PUT')!.body!)).toEqual({ path: FOLDER });
  });

  it('shows the waiting dots while Steward restores', async () => {
    stub([WAITING]);
    show();
    expect(await screen.findByText(C.RESTORING_BOOKS)).toBeInTheDocument();
  });

  it('the screen has no field for a key, in every state', async () => {
    for (const v of [NONE_BOUND, BOUND_TWO_RUNS, WAITING, DONE, view({ status: status({ state: 'failed', refused: 'wrong_key' }) })]) {
      stub([v]);
      const { unmount } = render(<RestoreNew onClose={vi.fn()} pollMs={5} />);
      await screen.findByRole('heading', { level: 1 });
      await screen.findByText(v.folder ? canReadLine : C.BACKUP_FOLDER);
      const boxes = screen.queryAllByRole('textbox');
      expect(boxes.length).toBe(v.folder ? 0 : 1);
      if (boxes[0]) expect(boxes[0]).toHaveAccessibleName(C.BACKUP_FOLDER);
      unmount();
    }
  });

  it('fills the folder field with the suggested folder', async () => {
    stub([NONE_BOUND]);
    show();
    expect(await screen.findByRole('textbox', { name: C.BACKUP_FOLDER })).toHaveValue(FOLDER);
  });

  it('a folder with no backups offers no key button', async () => {
    stub([view({ status: status({ runs: 0, newest: null }) })]);
    show();
    expect(await screen.findByText(C.NO_RUNS)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: C.ENTER_KEY })).toBeNull();
  });

  it('a folder Steward cannot read says so and binds nothing', async () => {
    stub([NONE_BOUND], { 'PUT /api/restore-from': () => json({ error: 'unreadable' }, 422) });
    show();
    fireEvent.click(await screen.findByRole('button', { name: C.USE_FOLDER }));
    expect(await screen.findByText(C.CANT_READ)).toBeInTheDocument();
    expect(screen.queryByText(canReadLine)).toBeNull();
  });

  it("a refused folder shows the backups folder's words for its code", async () => {
    stub([NONE_BOUND], { 'PUT /api/restore-from': () => json({ error: 'relative' }, 422) });
    show();
    fireEvent.click(await screen.findByRole('button', { name: C.USE_FOLDER }));
    expect(await screen.findByText(C.FOLDER_ERRORS.relative)).toBeInTheDocument();
  });

  it.each(['wrong_key', 'linked'])('a failed restore (%s) says why, that this Steward is still empty, and offers the key again', async (code) => {
    stub([view({ status: status({ state: 'failed', refused: code }) })]);
    show();
    expect(await screen.findByText(C.RESTORE_NEW_WORDS[code]!)).toBeInTheDocument();
    expect(screen.getByText(C.STILL_EMPTY)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: C.ENTER_KEY })).toBeInTheDocument();
  });

  it.each(['stuck', 'unfinished'])('a restore that is %s says so and offers neither the key nor an empty Steward', async (code) => {
    stub([view({ status: status({ state: 'failed', refused: code }) })]);
    show();
    expect(await screen.findByText(C.RESTORE_NEW_WORDS[code]!)).toBeInTheDocument();
    expect(screen.queryByText(C.STILL_EMPTY)).toBeNull();
    expect(screen.queryByRole('button', { name: C.ENTER_KEY })).toBeNull();
  });

  it('Steward stopped for three polls offers Start Steward, which starts it', async () => {
    const { calls } = stub([WAITING, view({ running: false, status: null })]);
    show();
    await screen.findByText(C.RESTORING_BOOKS);
    expect(screen.queryByText(C.STOPPED_TO_RESTORE)).toBeNull();
    fireEvent.click(await screen.findByRole('button', { name: C.START_STEWARD }));
    expect(screen.getByText(C.STOPPED_TO_RESTORE)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: C.STOP_READING })).toBeInTheDocument();     // a folder gone keeps it down
    expect(calls.some((c) => c.method === 'POST' && c.path === '/api/start')).toBe(true);
  });

  // A restore Steward's own start left half done (private #219): Steward is down, so a runner is asked where it stands.
  const DOWN = view({ running: false, status: null, can: false, why: 'not_running' });
  const halted = (refused: string) => () => json({ status: status({ people: true, state: 'failed', refused }) });
  const downs = (calls: Call[]) => calls.filter((c) => c.path === '/api/restore-from/down').length;

  it.each(['stuck', 'unfinished'])('opened on a stopped Steward whose restore is %s, it says so and Finish the restore finishes it', async (code) => {
    const { calls } = stub([DOWN, view({ status: null }), DONE], {
      'GET /api/restore-from/down': halted(code),
      'POST /api/restore-from/finish': () => json({ outcome: 'finished', refused: null }),
    });
    show();
    expect(await screen.findByText(C.RESTORE_NEW_WORDS[code]!)).toBeInTheDocument();
    expect(screen.queryByText(C.STILL_EMPTY)).toBeNull();
    expect(screen.queryByText(C.notRunningReads(FOLDER))).toBeNull();
    expect(screen.queryByText(C.STOPPED_TO_RESTORE)).toBeNull();
    expect(screen.queryByText(canReadLine)).toBeNull();                       // the runner can't say what is in the folder
    expect(screen.queryByText(C.NO_RUNS)).toBeNull();
    for (const name of [C.ENTER_KEY, C.START_STEWARD, C.STOP_READING, C.NEW_ACCOUNT_INSTEAD]) expect(screen.queryByRole('button', { name })).toBeNull();
    expect(screen.queryByRole('textbox')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: C.FINISH_RESTORE }));
    expect(await screen.findByText(C.BOOKS_BACK)).toBeInTheDocument();
    const posts = calls.filter((c) => c.method === 'POST');
    expect(posts).toEqual([{ path: '/api/restore-from/finish', method: 'POST', body: null }]);
    expect(downs(calls)).toBe(1);
    expect(screen.queryByRole('button', { name: C.FINISH_RESTORE })).toBeNull();
  });

  // Docker starts a halted Steward again, so it is found restarting: the manager starts no runner beside it and says so.
  it('opened on a Steward that keeps stopping, it says so and Finish the restore finishes it', async () => {
    const { calls } = stub([DOWN, view({ status: null }), DONE], {
      'GET /api/restore-from/down': halted('restarting'),
      'POST /api/restore-from/finish': () => json({ outcome: 'finished', refused: null }),
    });
    show();
    expect(await screen.findByText(C.KEEPS_STOPPING)).toBeInTheDocument();
    expect(screen.queryByText(C.RESTORE_NEW_WORDS.interrupted!)).toBeNull();
    expect(screen.queryByText(C.STILL_EMPTY)).toBeNull();
    for (const name of [C.ENTER_KEY, C.START_STEWARD, C.STOP_READING, C.NEW_ACCOUNT_INSTEAD]) expect(screen.queryByRole('button', { name })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: C.FINISH_RESTORE }));
    expect(await screen.findByText(C.BOOKS_BACK)).toBeInTheDocument();
    expect(calls.filter((c) => c.method === 'POST')).toEqual([{ path: '/api/restore-from/finish', method: 'POST', body: null }]);
    expect(screen.queryByText(C.KEEPS_STOPPING)).toBeNull();
  });

  it('a Steward that keeps stopping with no restore to finish is no longer said to be finishing one', async () => {
    const { calls } = stub([DOWN], {
      'GET /api/restore-from/down': halted('restarting'),
      'POST /api/restore-from/finish': () => json({ outcome: 'nothing', refused: null }),
    });
    show();
    fireEvent.click(await screen.findByRole('button', { name: C.FINISH_RESTORE }));
    await vi.waitFor(() => expect(downs(calls)).toBe(2));
    await vi.waitFor(() => expect(screen.queryByText(C.KEEPS_STOPPING)).toBeNull());
    expect(screen.queryByRole('button', { name: C.FINISH_RESTORE })).toBeNull();
  });

  it.each([['interrupted', 'interrupted'], [null, 'no reason given']])('a finish Steward refuses (%s) leaves the one line to show someone who can help', async (code, said) => {
    stub([DOWN], {
      'GET /api/restore-from/down': halted('stuck'),
      'POST /api/restore-from/finish': () => json({ outcome: 'refused', refused: code }),
    });
    show();
    fireEvent.click(await screen.findByRole('button', { name: C.FINISH_RESTORE }));
    expect(await screen.findByText(C.FINISH_REFUSED)).toBeInTheDocument();
    expect(screen.getByText(`steward restore --resume refused (${said}). See "A restore that stopped partway" in docs/guides/backups.md.`)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: C.START_STEWARD })).toBeNull();
    expect(screen.queryByText(C.STILL_EMPTY)).toBeNull();
  });

  it('a finish the window could not run says so, and one that found nothing to finish looks again', async () => {
    let n = 0;
    const { calls } = stub([DOWN], {
      'GET /api/restore-from/down': halted('unfinished'),
      'POST /api/restore-from/finish': () => (n++ === 0 ? json({ error: 'no_docker' }, 503) : json({ outcome: 'nothing', refused: null })),
    });
    show();
    fireEvent.click(await screen.findByRole('button', { name: C.FINISH_RESTORE }));
    expect(await screen.findByText(C.FINISH_FAILED)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: C.FINISH_RESTORE }));
    await vi.waitFor(() => expect(downs(calls)).toBe(2));
    expect(screen.queryByText(C.FINISH_FAILED)).toBeNull();
  });

  it('a restore that stops Steward for good is found after three polls, and Finish the restore takes the place of Start Steward', async () => {
    const { calls } = stub([WAITING, view({ running: false, status: null })], { 'GET /api/restore-from/down': halted('stuck') });
    show();
    await screen.findByText(C.RESTORING_BOOKS);
    expect(await screen.findByRole('button', { name: C.FINISH_RESTORE })).toBeInTheDocument();
    expect(screen.getByText(C.RESTORE_NEW_WORDS.stuck!)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: C.START_STEWARD })).toBeNull();
    expect(screen.queryByText(C.RESTORING_BOOKS)).toBeNull();
    const looks = () => calls.filter((c) => c.method === 'GET' && c.path === '/api/restore-from').length;
    const before = looks();
    await vi.waitFor(() => expect(looks()).toBeGreaterThanOrEqual(before + 3));   // more polls find Steward still down
    expect(downs(calls)).toBe(1);                                                  // and the runner isn't asked again
  });

  it('a stopped Steward with no restore half done claims nothing of the folder from what the runner counted', async () => {
    const { calls } = stub([DOWN], { 'GET /api/restore-from/down': () => json({ status: status({ folder: false, runs: 0, newest: null }) }) });
    show();
    expect(await screen.findByText(C.notRunningReads(FOLDER))).toBeInTheDocument();
    await vi.waitFor(() => expect(downs(calls)).toBe(1));
    expect(screen.queryByText(C.NO_RUNS)).toBeNull();
    expect(screen.queryByText(canReadLine)).toBeNull();
    expect(screen.queryByRole('button', { name: C.FINISH_RESTORE })).toBeNull();
    expect(screen.getByRole('button', { name: C.STOP_READING })).toBeInTheDocument();
  });

  it('a running Steward is never asked of a runner', async () => {
    const { calls } = stub([WAITING, DONE]);
    show();
    expect(await screen.findByText(C.BOOKS_BACK)).toBeInTheDocument();
    expect(downs(calls)).toBe(0);
  });

  it('a Steward still running with a restore half done offers Finish the restore too', async () => {
    stub([view({ can: false, why: 'has_account', status: status({ people: true, state: 'failed', refused: 'unfinished' }) })]);
    show();
    expect(await screen.findByRole('button', { name: C.FINISH_RESTORE })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: C.STOP_READING })).toBeNull();
  });

  it('with no folder bound and a restore half done, the folder is not asked for', async () => {
    stub([view({ folder: null, running: false, status: null, can: false, why: 'not_running' })], { 'GET /api/restore-from/down': halted('stuck') });
    show();
    expect(await screen.findByRole('button', { name: C.FINISH_RESTORE })).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(screen.getByRole('button', { name: C.BACK_TO_STEWARD })).toBeInTheDocument();
  });

  it('Stop reading it unbinds, and says it restarts Steward once', async () => {
    const { calls } = stub([DONE]);
    show();
    expect(await screen.findByText(C.stillReads(FOLDER))).toBeInTheDocument();
    expect(screen.getByText(C.RESTARTS_ONCE)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: C.STOP_READING }));
    const put = calls.find((c) => c.method === 'PUT')!;
    expect(JSON.parse(put.body!)).toEqual({ path: null });
    expect(await screen.findByText(C.BOOKS_BACK)).toBeInTheDocument();      // the screen stays on done, not back on the field
    expect(screen.queryByRole('textbox')).toBeNull();
  });

  it('a bound folder with Steward stopped claims nothing, says why it may not start, and Stop reading it unbinds', async () => {
    const { calls } = stub([view({ running: false, status: null, can: false, why: 'not_running' }), NONE_BOUND]);
    show();
    expect(await screen.findByText(C.notRunningReads(FOLDER))).toBeInTheDocument();
    expect(screen.queryByText(canReadLine)).toBeNull();                       // nobody has said Steward can read it
    expect(screen.queryByText(C.NO_RUNS)).toBeNull();
    expect(screen.queryByRole('button', { name: C.ENTER_KEY })).toBeNull();
    expect(screen.getByText(C.RESTARTS_ONCE)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: C.STOP_READING }));
    await vi.waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(JSON.parse(calls.find((c) => c.method === 'PUT')!.body!)).toEqual({ path: null });
    expect(await screen.findByRole('textbox', { name: C.BACKUP_FOLDER })).toHaveValue(FOLDER);   // back to choosing one
  });

  it('with an account and no restore of its own, there is no key button and Stop reading it is offered', async () => {
    const { calls } = stub([view({ can: false, why: 'has_account', status: status({ people: true }) })]);
    show();
    expect(await screen.findByText(canReadLine)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: C.ENTER_KEY })).toBeNull();
    expect(screen.getByText(C.RESTARTS_ONCE)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: C.STOP_READING }));
    await vi.waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(JSON.parse(calls.find((c) => c.method === 'PUT')!.body!)).toEqual({ path: null });
  });

  it('a running Steward with a folder and no account offers the key, not Stop reading it', async () => {
    for (const v of [BOUND_TWO_RUNS, WAITING]) {
      stub([v]);
      const { unmount } = render(<RestoreNew onClose={vi.fn()} pollMs={5} />);
      await screen.findByText(canReadLine);
      expect(screen.queryByRole('button', { name: C.STOP_READING })).toBeNull();
      unmount();
    }
  });

  it('Make a new account instead unbinds a folder no restore used, then closes', async () => {
    const { calls } = stub([BOUND_TWO_RUNS]);
    const onClose = show();
    fireEvent.click(await screen.findByRole('button', { name: C.NEW_ACCOUNT_INSTEAD }));
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(JSON.parse(calls.find((c) => c.method === 'PUT')!.body!)).toEqual({ path: null });
  });

  it('Make a new account instead closes at once when no folder is bound', async () => {
    const { calls } = stub([NONE_BOUND]);
    const onClose = show();
    fireEvent.click(await screen.findByRole('button', { name: C.NEW_ACCOUNT_INSTEAD }));
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(calls.some((c) => c.method === 'PUT')).toBe(false);
  });

  it('while another run holds the install it says which and changes nothing', async () => {
    stub([NONE_BOUND], {
      'PUT /api/restore-from': () => json({ error: 'busy', who: 'update' }, 409),
      'GET /api/busy': () => json({ who: 'update' }),
    });
    show();
    fireEvent.click(await screen.findByRole('button', { name: C.USE_FOLDER }));
    expect(await screen.findByRole('alert')).toHaveTextContent('An update is running.');
    expect(screen.queryByText(canReadLine)).toBeNull();
  });
});

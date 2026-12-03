import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setCurrentBook } from '../../api/book';
import { callsTo, reply, stubFetch } from '../../test-utils';
import { STOPPED_TO_RESTORE as WINDOW_SAYS } from '../../manager/copy';
import * as C from './copy';
import { DOWN_LIMIT, NONE_LIMIT, Restore } from './Restore';

beforeEach(() => setCurrentBook(null));
afterEach(() => { vi.unstubAllGlobals(); setCurrentBook('ours'); localStorage.clear(); sessionStorage.clear(); });

const TOKEN = 'A'.repeat(43);
const KEY = 'ab12'.repeat(16);
const RUNS = [
  { stamp: '20261120-030000', made_at: '2026-11-20T03:00:00', files: 3 },
  { stamp: '20261119-030000', made_at: '2026-11-19T03:00:00', files: 3 },
];
const LOOK = { folder: '/restore-from', runs: RUNS };
const WAITING = { state: 'waiting', refused: null, stamp: null };

const DOWN_AFTER = 4;        // failed asks in a row before the page stops, in these tests

function show(props: { managed?: boolean; onBack?: () => void } = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <Restore token={TOKEN} managed={props.managed ?? true} onBack={props.onBack ?? (() => {})} pollMs={5} downLimit={DOWN_AFTER} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
const field = () => screen.findByLabelText(C.SPARE_KEY);
const restore = () => fireEvent.click(screen.getByRole('button', { name: C.RESTORE }));
const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });

describe('Restore from a backup', () => {
  it('shows the newest backup and its folder, and sends the key only in a request body', async () => {
    const f = stubFetch({ 'POST /api/setup/restore/look': LOOK, 'POST /api/setup/restore': () => reply({ restoring: true, stamp: RUNS[0].stamp }, 202), 'GET /api/setup/restore': WAITING });
    show();
    expect(await screen.findByText(/Backup from .*, in \/restore-from\./)).toBeInTheDocument();
    type(await field(), KEY);
    restore();
    const post = callsTo(f, 'POST', '/api/setup/restore').find((c) => c.url === '/api/setup/restore')!;
    expect(post.body).toEqual({ token: TOKEN, key: KEY });
    expect(f.mock.calls.every(([u]) => !String(u).includes(KEY))).toBe(true);
    expect(await screen.findByText(C.KEY_OK)).toBeInTheDocument();
    expect(screen.getByText(C.RESTORING)).toBeInTheDocument();
    expect(screen.getByLabelText(C.SPARE_KEY)).toHaveValue('');
  });

  it('nothing of the key reaches browser storage, the address or history', async () => {
    stubFetch({
      'POST /api/setup/restore/look': LOOK,
      'POST /api/setup/restore': (_u: string, init: RequestInit) => (JSON.parse(String(init.body)).key === KEY
        ? reply({ restoring: true, stamp: RUNS[0].stamp }, 202) : reply({ error: C.WORDS.wrong_key, code: 'wrong_key' }, 422)),
      'GET /api/setup/restore': WAITING,
    });
    show();
    type(await field(), 'cd34'.repeat(16));
    restore();
    await screen.findByText(C.WORDS.wrong_key);
    type(screen.getByLabelText(C.SPARE_KEY), KEY);
    restore();
    await screen.findByText(C.KEY_OK);
    const held = JSON.stringify([{ ...localStorage }, { ...sessionStorage }, window.location.href, window.history.state]);
    for (const k of [KEY, 'cd34'.repeat(16)]) for (let i = 0; i + 8 <= k.length; i += 4) expect(held).not.toContain(k.slice(i, i + 8));
  });

  it("a wrong key keeps the form with the server's words and offers an earlier backup", async () => {
    const f = stubFetch({
      'POST /api/setup/restore/look': LOOK,
      'POST /api/setup/restore': (_u: string, init: RequestInit) => (JSON.parse(String(init.body)).stamp
        ? reply({ restoring: true, stamp: RUNS[1].stamp }, 202) : reply({ error: C.WORDS.wrong_key, code: 'wrong_key' }, 422)),
      'GET /api/setup/restore': WAITING,
    });
    show();
    expect(screen.queryByLabelText(C.EARLIER)).toBeNull();
    type(await field(), KEY);
    restore();
    expect(await screen.findByText(C.WORDS.wrong_key)).toBeInTheDocument();
    expect(screen.getByLabelText(C.SPARE_KEY)).toHaveValue('');
    const pick = screen.getByLabelText(C.EARLIER);
    expect(pick.querySelectorAll('option')).toHaveLength(2);
    expect(pick).toHaveValue(RUNS[0].stamp);
    type(pick, RUNS[1].stamp);
    type(screen.getByLabelText(C.SPARE_KEY), KEY);
    restore();
    await screen.findByText(C.KEY_OK);
    const sent = callsTo(f, 'POST', '/api/setup/restore').filter((c) => c.url === '/api/setup/restore').map((c) => c.body);
    expect(sent[1]).toEqual({ token: TOKEN, key: KEY, stamp: RUNS[1].stamp });
  });

  it('a loaded file fills the field', async () => {
    stubFetch({ 'POST /api/setup/restore/look': LOOK });
    show();
    const input = (await screen.findByLabelText(C.LOAD_FILE)) as HTMLInputElement;
    expect(input).toHaveAttribute('accept', '.txt,text/plain');
    const text = `Steward spare key\n${KEY.match(/.{4}/g)!.join(' ')}\n`;
    fireEvent.change(input, { target: { files: [new File([text], 'steward-spare-key.txt', { type: 'text/plain' })] } });
    await waitFor(() => expect((screen.getByLabelText(C.SPARE_KEY) as HTMLTextAreaElement).value).toBe(text));
  });

  it('a file that is too big or not text is refused before it is read into the page', async () => {
    stubFetch({ 'POST /api/setup/restore/look': LOOK });
    show();
    const input = (await screen.findByLabelText(C.LOAD_FILE)) as HTMLInputElement;
    const big = new File(['x'], 'big.txt', { type: 'text/plain' });
    Object.defineProperty(big, 'size', { value: 5 * 1024 * 1024 });
    const png = new File(['x'], 'key.png', { type: 'image/png' });
    const read = vi.spyOn(File.prototype, 'text');
    for (const file of [big, png]) {
      fireEvent.change(input, { target: { files: [file] } });
      expect(await screen.findByText(C.NOT_A_KEY_FILE)).toBeInTheDocument();
    }
    expect(read).not.toHaveBeenCalled();
    expect(screen.getByLabelText(C.SPARE_KEY)).toHaveValue('');
    read.mockRestore();
  });

  it('with no folder it says where to choose one, and Back returns to the account form', async () => {
    stubFetch({ 'POST /api/setup/restore/look': { folder: null, runs: [] } });
    const back = vi.fn();
    show({ managed: true, onBack: back });
    expect(await screen.findByText(C.NO_FOLDER_MANAGED)).toBeInTheDocument();
    expect(screen.queryByLabelText(C.SPARE_KEY)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: C.BACK }));
    expect(back).toHaveBeenCalled();
  });

  it('by hand, with no folder, it links the backups guide', async () => {
    stubFetch({ 'POST /api/setup/restore/look': { folder: null, runs: [] } });
    show({ managed: false });
    expect(await screen.findByText(C.NO_FOLDER_HAND)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: C.BACKUPS_GUIDE_LINK })).toHaveAttribute('href', C.BACKUPS_GUIDE);
  });

  it('done says the books are back, that the empty Steward was replaced, and links to sign in', async () => {
    stubFetch({ 'POST /api/setup/restore/look': LOOK, 'POST /api/setup/restore': () => reply({ restoring: true, stamp: RUNS[0].stamp }, 202),
      'GET /api/setup/restore': { state: 'done', refused: null, stamp: RUNS[0].stamp } });
    show();
    type(await field(), KEY);
    restore();
    expect(await screen.findByRole('heading', { name: C.DONE_HEADING })).toBeInTheDocument();
    expect(screen.getByText(C.DONE)).toBeInTheDocument();
    expect(screen.getByText(C.EMPTY_REPLACED)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: C.SIGN_IN })).toHaveAttribute('href', '/login');
  });

  it.each(['damaged', 'linked'])('a restore that failed as %s says why and that this Steward is still empty', async (code) => {
    stubFetch({ 'POST /api/setup/restore/look': LOOK, 'POST /api/setup/restore': () => reply({ restoring: true, stamp: RUNS[0].stamp }, 202),
      'GET /api/setup/restore': { state: 'failed', refused: code, stamp: RUNS[0].stamp } });
    show();
    type(await field(), KEY);
    restore();
    expect(await screen.findByText(C.WORDS[code]!)).toBeInTheDocument();
    expect(screen.getByText(C.STILL_EMPTY)).toBeInTheDocument();
    expect(screen.getByLabelText(C.SPARE_KEY)).toBeEnabled();
    expect(screen.getByRole('button', { name: C.RESTORE })).toBeEnabled();
  });

  it('a poll that fails while Steward restarts is still waiting', async () => {
    let n = 0;
    stubFetch({ 'POST /api/setup/restore/look': LOOK, 'POST /api/setup/restore': () => reply({ restoring: true, stamp: RUNS[0].stamp }, 202),
      'GET /api/setup/restore': () => (++n < 3 ? reply({ error: 'down' }, 502) : reply({ state: 'done', refused: null, stamp: RUNS[0].stamp })) });
    show();
    type(await field(), KEY);
    restore();
    expect(await screen.findByRole('heading', { name: C.DONE_HEADING })).toBeInTheDocument();
    expect(n).toBeGreaterThanOrEqual(3);
  });

  // Steward that stays down (private #219): a restore that stopped partway stops it at every start, so no ask is answered.
  const taken = { 'POST /api/setup/restore/look': LOOK, 'POST /api/setup/restore': () => reply({ restoring: true, stamp: RUNS[0].stamp }, 202) };

  it.each([[true, C.STOPPED_MANAGED], [false, C.STOPPED_HAND]])('a Steward that stays down is no longer asked, and the page says what the window says (managed: %s)', async (managed, where) => {
    let n = 0;
    stubFetch({ ...taken, 'GET /api/setup/restore': () => { n += 1; return reply({ error: 'down' }, 502); } });
    show({ managed });
    type(await field(), KEY);
    restore();
    expect(await screen.findByText(C.STOPPED_TO_RESTORE)).toBeInTheDocument();
    expect(screen.getByText(where)).toBeInTheDocument();
    expect(screen.queryByText(C.RESTORING)).toBeNull();
    expect(screen.queryByText(C.STILL_EMPTY)).toBeNull();
    expect(screen.queryByLabelText(C.SPARE_KEY)).toBeNull();
    expect(screen.queryByRole('button', { name: C.RESTORE })).toBeNull();
    expect(screen.queryByRole('button', { name: C.BACK })).toBeNull();
    // The limit ended the waiting phase, whose poll is the only thing that asks.
    expect(n).toBe(DOWN_AFTER);
    expect(C.STOPPED_TO_RESTORE).toBe(WINDOW_SAYS);
    expect(C.STOPPED_MANAGED).toBe('Go back to the setup window to finish the restore.');
    expect(C.STOPPED_HAND).toBe('Follow "A restore that stopped partway" in docs/guides/backups.md.');
    expect(DOWN_LIMIT).toBe(90);            // three minutes of asks, 2 seconds apart
  });

  it('Check again asks again, and a Steward that came back says the books are back', async () => {
    let up = false;
    let n = 0;
    stubFetch({ ...taken, 'GET /api/setup/restore': () => { n += 1; return up ? reply({ state: 'done', refused: null, stamp: RUNS[0].stamp }) : reply({ error: 'down' }, 502); } });
    show();
    type(await field(), KEY);
    restore();
    await screen.findByText(C.STOPPED_TO_RESTORE);
    up = true;
    fireEvent.click(screen.getByRole('button', { name: C.CHECK_AGAIN }));
    expect(await screen.findByRole('heading', { name: C.DONE_HEADING })).toBeInTheDocument();
    expect(n).toBe(DOWN_AFTER + 1);
  });

  it('asks that fail count only in a row: an answer between them starts the count again', async () => {
    let n = 0;
    const answers = [...Array(DOWN_AFTER - 1).fill('down'), 'waiting', ...Array(DOWN_AFTER - 1).fill('down'), 'done'];
    stubFetch({ ...taken, 'GET /api/setup/restore': () => {
      const a = answers[Math.min(n++, answers.length - 1)];
      return a === 'down' ? reply({ error: 'down' }, 502) : reply({ state: a, refused: null, stamp: RUNS[0].stamp });
    } });
    show();
    type(await field(), KEY);
    restore();
    expect(await screen.findByRole('heading', { name: C.DONE_HEADING })).toBeInTheDocument();
    expect(n).toBe(answers.length);
  });

  it('done says how many books came back without their files', async () => {
    stubFetch({ 'POST /api/setup/restore/look': LOOK, 'POST /api/setup/restore': () => reply({ restoring: true, stamp: RUNS[0].stamp }, 202),
      'GET /api/setup/restore': { state: 'done', refused: null, stamp: RUNS[0].stamp, without: 2 } });
    show();
    type(await field(), KEY);
    restore();
    expect(await screen.findByRole('heading', { name: C.DONE_HEADING })).toBeInTheDocument();
    expect(screen.getByText(C.without(2))).toBeInTheDocument();
    expect(C.without(2)).toBe("2 archived books and Samples came back without their files, since the backup lists them but doesn't hold them.");
    expect(C.without(1)).toBe("1 archived book or Sample came back without its file, since the backup lists it but doesn't hold it.");
  });

  it('done with every book whole says nothing of files', async () => {
    stubFetch({ 'POST /api/setup/restore/look': LOOK, 'POST /api/setup/restore': () => reply({ restoring: true, stamp: RUNS[0].stamp }, 202),
      'GET /api/setup/restore': { state: 'done', refused: null, stamp: RUNS[0].stamp, without: 0 } });
    show();
    type(await field(), KEY);
    restore();
    expect(await screen.findByRole('heading', { name: C.DONE_HEADING })).toBeInTheDocument();
    expect(screen.queryByText(/without (its|their) file/)).not.toBeInTheDocument();
  });

  it.each(['stuck', 'unfinished'])('a restore that is %s says so, stops asking, and offers neither the form nor an empty Steward', async (code) => {
    let n = 0;
    stubFetch({ 'POST /api/setup/restore/look': LOOK, 'POST /api/setup/restore': () => reply({ restoring: true, stamp: RUNS[0].stamp }, 202),
      'GET /api/setup/restore': () => { n += 1; return reply({ state: 'failed', refused: code, stamp: RUNS[0].stamp, without: null }); } });
    show();
    type(await field(), KEY);
    restore();
    expect(await screen.findByText(C.WORDS[code]!)).toBeInTheDocument();
    expect(screen.queryByText(C.STILL_EMPTY)).toBeNull();
    expect(screen.queryByLabelText(C.SPARE_KEY)).toBeNull();
    expect(screen.queryByRole('button', { name: C.RESTORE })).toBeNull();
    expect(screen.queryByRole('button', { name: C.BACK })).toBeNull();
    // The answer ended the waiting phase, whose poll is the only thing that asks: it asked once.
    expect(n).toBe(1);
  });

  it('a restore Steward no longer has waiting stops asking and says so, with the form back', async () => {
    let n = 0;
    stubFetch({ 'POST /api/setup/restore/look': LOOK, 'POST /api/setup/restore': () => reply({ restoring: true, stamp: RUNS[0].stamp }, 202),
      'GET /api/setup/restore': () => { n += 1; return reply({ state: 'none', refused: null, stamp: null, without: null }); } });
    show();
    type(await field(), KEY);
    restore();
    expect(await screen.findByText(C.LOST)).toBeInTheDocument();
    expect(C.LOST).toBe('Steward has no restore waiting, so nothing was restored. Enter your spare key again.');
    expect(screen.getByLabelText(C.SPARE_KEY)).toBeEnabled();
    expect(screen.getByRole('button', { name: C.RESTORE })).toBeEnabled();
    // The form is back, so the waiting poll is off; it stopped at the limit.
    expect(n).toBe(NONE_LIMIT);
  });

  it('leaving the screen clears the key', async () => {
    // onBack here leaves the screen mounted, so the field shows whether Back itself emptied the key.
    stubFetch({ 'POST /api/setup/restore/look': LOOK });
    const back = vi.fn();
    show({ onBack: back });
    const el = await field();
    type(el, KEY);
    expect(el).toHaveValue(KEY);
    fireEvent.click(screen.getByRole('button', { name: C.BACK }));
    expect(back).toHaveBeenCalledTimes(1);
    expect(el).toHaveValue('');
  });
});

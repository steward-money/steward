import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { callsTo, reply, stubFetch, wrap, type Route } from '../../test-utils';
import { SpareKeyPanel } from './SpareKeyPanel';
import * as C from './copy';

const GROUPS = Array.from({ length: 16 }, (_, i) => (i * 4369 + 4096).toString(16).padStart(4, '0').slice(-4));
const KEY = { groups: GROUPS, file_name: 'steward-spare-key.txt', file_text: 'STEWARD SPARE KEY\n' + GROUPS.join(' '), shown_at: '2026-11-22T15:00:00+00:00' };
const HERE = { can_save: true, here: true, shown_at: null };

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
beforeEach(() => vi.clearAllMocks());

async function openSheet() {
  fireEvent.click(await screen.findByRole('button', { name: C.SAVE }));
  return screen.getByRole('dialog', { name: C.SHEET_TITLE });
}
async function showKey(status: Route = HERE) {
  const f = stubFetch({ '/api/spare-key': status, 'POST /api/spare-key': () => reply(KEY) });
  wrap(<SpareKeyPanel />);
  const sheet = await openSheet();
  fireEvent.change(within(sheet).getByLabelText(C.YOUR_PASSWORD), { target: { value: 'pw-one-two-3' } });
  fireEvent.click(within(sheet).getByRole('button', { name: C.SHOW_KEY }));
  await screen.findByRole('button', { name: C.DONE });
  return f;
}

describe('Your spare key', () => {
  it('asks for the password and a confirm, then shows the key in sixteen groups', async () => {
    const f = await showKey();
    expect(callsTo(f, 'POST', '/api/spare-key')[0].body).toEqual({ password: 'pw-one-two-3', confirm: true });
    const list = screen.getByRole('list', { name: C.KEY_LABEL });
    expect(within(list).getAllByRole('listitem').map((li) => li.textContent)).toEqual(GROUPS);
  });

  it('shows a wrong password on its field and counts nothing on the client', async () => {
    const f = stubFetch({ '/api/spare-key': HERE, 'POST /api/spare-key': () => reply({ error: "That password isn't right.", field: 'password' }, 403) });
    wrap(<SpareKeyPanel />);
    const sheet = await openSheet();
    const box = within(sheet).getByLabelText(C.YOUR_PASSWORD);
    fireEvent.change(box, { target: { value: 'nope' } });
    fireEvent.click(within(sheet).getByRole('button', { name: C.SHOW_KEY }));
    expect(await within(sheet).findByText("That password isn't right.")).toBeInTheDocument();
    expect(box).toHaveAttribute('aria-invalid', 'true');
    expect(screen.queryByRole('button', { name: C.DONE })).toBeNull();
    expect(callsTo(f, 'POST', '/api/spare-key')).toHaveLength(1);
  });

  it("saves the server's file text under its file name", async () => {
    const made: Blob[] = [];
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: (b: Blob) => { made.push(b); return 'blob:x'; }, revokeObjectURL: vi.fn() }));
    const names: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) { names.push(this.download); });
    await showKey();
    fireEvent.click(screen.getByRole('button', { name: C.SAVE_FILE }));
    expect(names).toEqual(['steward-spare-key.txt']);
    expect(made[0].type).toBe('text/plain');
    expect(await made[0].text()).toBe(KEY.file_text);
  });

  it('prints only the key block', async () => {
    const print = vi.spyOn(window, 'print').mockImplementation(() => {});
    await showKey();
    fireEvent.click(screen.getByRole('button', { name: C.PRINT }));
    expect(print).toHaveBeenCalledOnce();
    const block = document.querySelector('.spare-key-print');
    expect(block).not.toBeNull();
    expect(within(block as HTMLElement).getByRole('heading', { name: C.PRINT_HEADING, hidden: true })).toBeInTheDocument();
    expect(block).toHaveTextContent(C.COPY_OF);
    const css = readFileSync('src/screens/sparekey/sparekey.css', 'utf8');
    const printRules = css.slice(css.indexOf('@media print'));
    expect(printRules).toMatch(/body:has\(\.spare-key-print\) \*\s*\{\s*visibility:\s*hidden/);
    expect(printRules).toMatch(/body:has\(\.spare-key-print\) \.spare-key-print\s*,\s*body:has\(\.spare-key-print\) \.spare-key-print \*\s*\{\s*visibility:\s*visible/);
  });

  it('forgets the key on Done and on leaving, and leaves a line that stays', async () => {
    await showKey();
    expect(screen.getByText(GROUPS[3])).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: C.DONE }));
    for (const g of GROUPS) expect(screen.queryByText(g)).toBeNull();
    expect(screen.getByText(/^Last shown .+\.$/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: C.SAVE })).toBeInTheDocument();
  });

  it('forgets the key when the panel goes away', async () => {
    const f = stubFetch({ '/api/spare-key': HERE, 'POST /api/spare-key': () => reply(KEY) });
    const { unmount } = wrap(<SpareKeyPanel />);
    const sheet = await openSheet();
    fireEvent.change(within(sheet).getByLabelText(C.YOUR_PASSWORD), { target: { value: 'pw-one-two-3' } });
    fireEvent.click(within(sheet).getByRole('button', { name: C.SHOW_KEY }));
    await screen.findByRole('button', { name: C.DONE });
    unmount();
    expect(document.body.textContent).not.toContain(GROUPS[3]);
    expect(f).toHaveBeenCalled();
  });

  it("says where to save it when this is not Steward's computer", async () => {
    stubFetch({ '/api/spare-key': { can_save: false, here: false, shown_at: null } });
    wrap(<SpareKeyPanel />);
    expect(await screen.findByText(C.NOT_HERE)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: C.SAVE })).toBeNull();
  });

  it('says when it was last shown, before asking again', async () => {
    stubFetch({ '/api/spare-key': { ...HERE, shown_at: '2026-11-20T15:00:00+00:00' } });
    wrap(<SpareKeyPanel onLater={() => {}} />);
    await waitFor(() => expect(screen.getByText(/^Last shown .+\.$/)).toBeInTheDocument());
    expect(screen.getByRole('button', { name: C.LATER })).toBeInTheDocument();
  });
});

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setCurrentBook } from '../../api/book';
import { callsTo, reply, stubFetch } from '../../test-utils';
import Setup from './Setup';
import * as C from './copy';

const passkeys = vi.hoisted(() => ({ supported: vi.fn(() => false), registerThisDevice: vi.fn(async () => ({})) }));
vi.mock('../../auth/passkeys', () => passkeys);

beforeEach(() => setCurrentBook(null));          // no book is open before anyone exists: /api/setup must be top-level
afterEach(() => { sessionStorage.clear(); vi.unstubAllGlobals(); setCurrentBook('ours'); passkeys.supported.mockReturnValue(false); passkeys.registerThisDevice.mockClear(); });

const TOKEN = 'A'.repeat(43);
function Where() { const l = useLocation(); return <p data-testid="where">{`${l.pathname}${l.hash}`}</p>; }
function open(path: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/setup" element={<><Setup /><Where /></>} />
          <Route path="/" element={<p>home page</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
function fill() {
  fireEvent.change(screen.getByLabelText(C.YOUR_NAME), { target: { value: 'Casey' } });
  fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'casey' } });
  fireEvent.change(screen.getByLabelText(C.EMAIL_LABEL), { target: { value: 'casey@example.com' } });
  fillPasswords('pw-first-person-1', 'pw-first-person-1');
}
function fillPasswords(first: string, second: string) {
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: first } });
  fireEvent.change(screen.getByLabelText('Password again'), { target: { value: second } });
}
const submit = () => fireEvent.click(screen.getByRole('button', { name: C.MAKE_ACCOUNT }));

describe('the first-run page (release spec, section 6)', () => {
  it('reads the token from the fragment once, then takes it out of the address', async () => {
    const f = stubFetch({ 'POST /api/setup/check': { ok: true } });
    open(`/setup#${TOKEN}`);
    expect(await screen.findByLabelText(C.YOUR_NAME)).toBeInTheDocument();
    expect(screen.getByTestId('where').textContent).toBe('/setup');
    const [call] = callsTo(f, 'POST', '/api/setup/check');
    expect(call.body).toEqual({ token: TOKEN });
    expect(call.url).toBe('/api/setup/check');
  });

  it('makes the account with the token in the body and lands on Home', async () => {
    const f = stubFetch({ 'POST /api/setup/check': { ok: true }, 'POST /api/setup': { user: { id: 1, username: 'casey', display_name: 'Casey' } } });
    open(`/setup#${TOKEN}`);
    await screen.findByLabelText(C.YOUR_NAME);
    fill();
    submit();
    expect(await screen.findByText('home page')).toBeInTheDocument();
    const [made] = callsTo(f, 'POST', '/api/setup').filter((c) => c.url === '/api/setup');
    expect(made.body).toMatchObject({ token: TOKEN, display_name: 'Casey', username: 'casey', email: 'casey@example.com', password: 'pw-first-person-1' });
  });

  it('makes an account with no email and goes home', async () => {
    const f = stubFetch({ 'POST /api/setup/check': { ok: true }, 'POST /api/setup': { user: { id: 1, username: 'casey', display_name: 'Casey' } } });
    open(`/setup#${TOKEN}`);
    await screen.findByLabelText(C.YOUR_NAME);
    fireEvent.change(screen.getByLabelText(C.YOUR_NAME), { target: { value: 'Casey' } });
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'casey' } });
    fillPasswords('pw-first-person-1', 'pw-first-person-1');
    submit();
    expect(await screen.findByText('home page')).toBeInTheDocument();
    const [made] = callsTo(f, 'POST', '/api/setup').filter((c) => c.url === '/api/setup');
    expect(made.body).toMatchObject({ email: '' });
  });

  it("shows the server's refusal on the field it names", async () => {
    stubFetch({ 'POST /api/setup/check': { ok: true }, 'POST /api/setup': () => reply({ error: 'That username is taken.', field: 'username' }, 400) });
    open(`/setup#${TOKEN}`);
    await screen.findByLabelText(C.YOUR_NAME);
    fill();
    submit();
    const field = await screen.findByText('That username is taken.');
    expect(screen.getByLabelText('Username')).toHaveAttribute('aria-describedby', expect.stringContaining(field.id));
    expect(screen.getByLabelText('Username')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.queryByText('home page')).toBeNull();
  });

  it('refuses to send while the passwords differ', async () => {
    const f = stubFetch({ 'POST /api/setup/check': { ok: true }, 'POST /api/setup': { user: { id: 1 } } });
    open(`/setup#${TOKEN}`);
    await screen.findByLabelText(C.YOUR_NAME);
    fill();
    fillPasswords('pw-first-person-1', 'pw-first-person-2');
    submit();
    expect(await screen.findByText("These don't match yet.")).toBeInTheDocument();
    expect(callsTo(f, 'POST', '/api/setup').filter((c) => c.url === '/api/setup')).toHaveLength(0);
  });

  it('offers no passkey after the account, at the local address', async () => {
    passkeys.supported.mockReturnValue(true);
    stubFetch({ 'POST /api/setup/check': { ok: true }, 'POST /api/setup': { user: { id: 1, username: 'casey', display_name: 'Casey' } } });
    open(`/setup#${TOKEN}`);
    await screen.findByLabelText(C.YOUR_NAME);
    fill();
    submit();
    expect(await screen.findByText('home page')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: C.ADD_PASSKEY })).toBeNull();
  });

  it('offers a passkey at an https address, which is final, and Not now still lands on Home', async () => {
    passkeys.supported.mockReturnValue(true);
    vi.stubGlobal('location', { ...window.location, protocol: 'https:' });
    stubFetch({ 'POST /api/setup/check': { ok: true }, 'POST /api/setup': { user: { id: 1, username: 'casey', display_name: 'Casey' } } });
    open(`/setup#${TOKEN}`);
    await screen.findByLabelText(C.YOUR_NAME);
    fill();
    submit();
    fireEvent.click(await screen.findByRole('button', { name: C.ADD_PASSKEY }));
    expect(await screen.findByText('home page')).toBeInTheDocument();
    expect(passkeys.registerThisDevice).toHaveBeenCalledWith(expect.any(String), 'pw-first-person-1');
  });

  it("shows the server's words when the link is gone, with the install guide's command set as code (#20)", async () => {
    stubFetch({ 'POST /api/setup/check': () => reply({ error: C.LINK_GONE }, 400) });
    open(`/setup#${TOKEN}`);
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe(C.LINK_GONE);
    expect(alert.querySelector('code')?.textContent).toBe('docker compose exec steward steward setup');
    expect(screen.queryByLabelText(C.YOUR_NAME)).toBeNull();
  });

  it('from the manager it says Step 3 of 6 and the managed words for a gone link', async () => {
    stubFetch({ 'POST /api/setup/check': { ok: true } });
    const first = open(`/setup?from=manager#${TOKEN}`);
    expect(await screen.findByLabelText(C.YOUR_NAME)).toBeInTheDocument();
    expect(screen.getByText('Step 3 of 6')).toBeInTheDocument();
    first.unmount();
    stubFetch({ 'POST /api/setup/check': () => reply({ error: C.LINK_GONE }, 400) });
    open(`/setup#${TOKEN}`);                   // the tab still remembers the manager
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe(C.LINK_GONE_MANAGED);
    expect(alert.querySelector('code')).toBeNull();
    expect(screen.getByText('Step 3 of 6')).toBeInTheDocument();
  });

  it('without it, no step caption and the terminal words', async () => {
    stubFetch({ 'POST /api/setup/check': () => reply({ error: C.LINK_GONE }, 400) });
    open(`/setup#${TOKEN}`);
    expect((await screen.findByRole('alert')).textContent).toBe(C.LINK_GONE);
    expect(screen.queryByText(/^Step \d of 6$/)).toBeNull();
  });

  it('with no token in the address it asks for the link, gives the command as code, and sends nothing', () => {
    const f = stubFetch({});
    open('/setup');
    const alert = screen.getByRole('alert');
    expect(alert.textContent).toBe(C.NO_LINK);
    expect(alert.querySelector('code')?.textContent).toBe('docker compose exec steward steward setup');
    expect(f).not.toHaveBeenCalled();
  });

  it('Restore from a backup sits below Create my account, and Back returns to the form', async () => {
    stubFetch({ 'POST /api/setup/check': { ok: true }, 'POST /api/setup/restore/look': { folder: null, runs: [] } });
    open(`/setup#${TOKEN}`);
    const link = await screen.findByRole('button', { name: C.RESTORE_LINK });
    expect(screen.getByRole('button', { name: C.MAKE_ACCOUNT }).compareDocumentPosition(link) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(link);
    expect(await screen.findByText(C.NO_FOLDER_HAND)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: C.RESTORE_HEADING })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: C.BACK }));
    expect(await screen.findByLabelText(C.YOUR_NAME)).toBeInTheDocument();
  });

  it('?restore=1 opens on it, with the same step caption', async () => {
    stubFetch({ 'POST /api/setup/check': { ok: true }, 'POST /api/setup/restore/look': { folder: null, runs: [] } });
    open(`/setup?from=manager&restore=1#${TOKEN}`);
    expect(await screen.findByText(C.NO_FOLDER_MANAGED)).toBeInTheDocument();
    expect(screen.getByText('Step 3 of 6')).toBeInTheDocument();
    expect(screen.queryByLabelText(C.YOUR_NAME)).toBeNull();
  });
});

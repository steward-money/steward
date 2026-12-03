import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@simplewebauthn/browser', async (orig) => ({
  ...(await orig<typeof import('@simplewebauthn/browser')>()),
  startRegistration: vi.fn(),
  browserSupportsWebAuthn: vi.fn(() => true),
}));

import { browserSupportsWebAuthn, startRegistration } from '@simplewebauthn/browser';
import { callsTo, reply, stubFetch } from '../test-utils';
import Join, { JOIN_TOKEN_KEY, takeJoinToken } from './Join';

const TOKEN = 'T'.repeat(43);
const ME = { user: { id: 3, username: 'sam', display_name: 'Sam', email: null, password: false }, books: [], session: { id: 1, device_label: 'x', created_at: '2026-10-01T00:00:00Z' } };
const CHECK = { book: 'Ours', inviter: 'Robin', name: 'Sam', again: false };
const GONE = 'This invite link has expired or was already used. Ask for a new one.';

function Landed() {
  const loc = useLocation();
  return <p>{`landed ${loc.pathname} ${JSON.stringify(loc.state)}`}</p>;
}
function open(hash = `#${TOKEN}`) {
  window.history.replaceState(null, '', `/join${hash}`);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/join${hash}`]}>
        <Routes>
          <Route path="/join" element={<Join />} />
          <Route path="/b/:slug" element={<Landed />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
const joins = (f: ReturnType<typeof stubFetch>) => callsTo(f, 'POST', '/api/join').filter((c) => c.url === '/api/join');
const routes = (over: Record<string, unknown> = {}) => ({
  'POST /api/join/check': CHECK,
  'POST /api/join/options': { options: { challenge: 'c' }, challenge_id: 'cid' },
  'POST /api/join': { book: { slug: 'ours', name: 'Ours' } },
  '/api/auth/me': ME,
  ...over,
});

beforeEach(() => { sessionStorage.clear(); vi.mocked(browserSupportsWebAuthn).mockReturnValue(true); vi.mocked(startRegistration).mockReset(); });
afterEach(() => vi.unstubAllGlobals());

describe('takeJoinToken', () => {
  const loc = (hash: string) => ({ hash, pathname: '/join' }) as Location;
  it('keeps a good fragment and takes it out of the address', () => {
    const hist = { replaceState: vi.fn() } as unknown as History;
    expect(takeJoinToken(loc(`#${TOKEN}`), hist, sessionStorage)).toBe(TOKEN);
    expect(sessionStorage.getItem(JOIN_TOKEN_KEY)).toBe(TOKEN);
    expect(hist.replaceState).toHaveBeenCalledWith(null, '', '/join');
  });
  it('falls back to the kept token, and ignores a fragment that is not one', () => {
    sessionStorage.setItem(JOIN_TOKEN_KEY, TOKEN);
    const hist = { replaceState: vi.fn() } as unknown as History;
    expect(takeJoinToken(loc('#short'), hist, sessionStorage)).toBe(TOKEN);
    expect(takeJoinToken(loc(`#${'!'.repeat(30)}`), hist, sessionStorage)).toBe(TOKEN);
    sessionStorage.clear();
    expect(takeJoinToken(loc(''), hist, sessionStorage)).toBeNull();
  });
  it('storage that throws still gives the token for this load', () => {
    const bad = { getItem() { throw new Error('no'); }, setItem() { throw new Error('no'); } } as unknown as Storage;
    const hist = { replaceState: vi.fn() } as unknown as History;
    expect(takeJoinToken(loc(`#${TOKEN}`), hist, bad)).toBe(TOKEN);
    expect(takeJoinToken(loc(''), hist, bad)).toBeNull();
    expect(takeJoinToken(loc(''), hist, null)).toBeNull();
  });
});

describe('the join page', () => {
  it('takes the token from the address at once and sends it only in a body', async () => {
    const f = stubFetch(routes());
    open();
    await screen.findByRole('heading', { name: 'Robin invited you to Steward' });
    expect(window.location.hash).toBe('');
    const checks = callsTo(f, 'POST', '/api/join/check');
    expect(checks).toHaveLength(1);
    expect(checks[0]!.body).toEqual({ token: TOKEN });
    expect(f.mock.calls.every(([url]) => !String(url).includes(TOKEN))).toBe(true);
  });
  it('shows who invited them and the name, then joins with a passkey and lands in the book', async () => {
    vi.mocked(startRegistration).mockResolvedValue({ id: 'cred' } as never);
    const f = stubFetch(routes());
    open();
    expect(await screen.findByText('Choose the name Steward calls you, then add a passkey on this phone. No password needed.')).toBeInTheDocument();
    const name = screen.getByLabelText('Your name') as HTMLInputElement;
    expect(name.value).toBe('Sam');
    fireEvent.change(name, { target: { value: 'Sammy' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add a passkey and join' }));
    const landed = await screen.findByText(/landed \/b\/ours/);
    expect(landed.textContent).toContain('"joined":"Ours"');
    expect(callsTo(f, 'POST', '/api/join/options')[0]!.body).toEqual({ token: TOKEN, name: 'Sammy' });
    expect(joins(f)[0]!.body).toMatchObject({ token: TOKEN, name: 'Sammy', challenge_id: 'cid', credential: { id: 'cred' } });
    expect(sessionStorage.getItem(JOIN_TOKEN_KEY)).toBeNull();
  });
  it('says the link is gone in plain words', async () => {
    stubFetch(routes({ 'POST /api/join/check': () => reply({ error: 'x' }, 404) }));
    open();
    expect(await screen.findByText(GONE)).toBeInTheDocument();
    expect(screen.queryByLabelText('Your name')).toBeNull();
  });
  it('says the link is gone when there is no token at all, without calling the server', async () => {
    const f = stubFetch(routes());
    open('');
    expect(await screen.findByText(GONE)).toBeInTheDocument();
    expect(f).not.toHaveBeenCalled();
  });
  it('says to open it on the phone when it is opened elsewhere', async () => {
    stubFetch(routes({ 'POST /api/join/check': () => reply({ error: 'at the phone', code: 'not_here' }, 409) }));
    open();
    expect(await screen.findByText('Open this link on the phone that will use Steward.')).toBeInTheDocument();
    expect(screen.queryByLabelText('Your name')).toBeNull();
  });
  it('says the browser cannot make a passkey before anything is made', async () => {
    vi.mocked(browserSupportsWebAuthn).mockReturnValue(false);
    const f = stubFetch(routes());
    open();
    expect(await screen.findByText("This browser can't make a passkey. Open the link in Safari or Chrome.")).toBeInTheDocument();
    expect(callsTo(f, 'POST', '/api/join/options')).toHaveLength(0);
    expect(joins(f)).toHaveLength(0);
  });
  it('a closed passkey prompt says so and lets them try again', async () => {
    vi.mocked(startRegistration).mockRejectedValueOnce(Object.assign(new Error('x'), { name: 'NotAllowedError' }))
      .mockResolvedValueOnce({ id: 'cred' } as never);
    const f = stubFetch(routes());
    open();
    fireEvent.click(await screen.findByRole('button', { name: 'Add a passkey and join' }));
    expect(await screen.findByText('The passkey prompt was closed or timed out. Try again.')).toBeInTheDocument();
    expect(joins(f)).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: 'Add a passkey and join' }));
    await screen.findByText(/landed \/b\/ours/);
    expect(joins(f)).toHaveLength(1);
  });
  it('invited again, it adds this phone under the name they have', async () => {
    vi.mocked(startRegistration).mockResolvedValue({ id: 'cred' } as never);
    const f = stubFetch(routes({ 'POST /api/join/check': { ...CHECK, again: true } }));
    open();
    expect(await screen.findByRole('heading', { name: 'Add this phone' })).toBeInTheDocument();
    expect(screen.queryByLabelText('Your name')).toBeNull();
    expect(screen.getByText('Sam')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Add a passkey and join' }));
    await screen.findByText(/landed \/b\/ours/);
    expect(callsTo(f, 'POST', '/api/join/options')[0]!.body).toEqual({ token: TOKEN, name: 'Sam' });
  });
  it("shows the server's words when joining is refused and keeps the form", async () => {
    vi.mocked(startRegistration).mockResolvedValue({ id: 'cred' } as never);
    stubFetch(routes({ 'POST /api/join/options': () => reply({ error: 'Use a name with letters in it.' }, 400) }));
    open();
    fireEvent.click(await screen.findByRole('button', { name: 'Add a passkey and join' }));
    await waitFor(() => expect(screen.getByText('Use a name with letters in it.')).toBeInTheDocument());
    expect(screen.getByLabelText('Your name')).toBeInTheDocument();
  });
});

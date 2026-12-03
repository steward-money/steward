import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { CheckStatus, PhoneError, PhoneProgress } from '../api';
import { PHONE_ERRORS } from '../copy';
import { Phone } from './Phone';

afterEach(() => vi.unstubAllGlobals());

const ADDRESS = 'https://steward.tail1234.ts.net';
const LOGIN = 'https://login.tailscale.com/a/1a2b3c4d5e';
const view = (over: Partial<PhoneProgress> = {}): PhoneProgress => ({
  phase: 'off', error: null, login_url: null, tailnet: null, missing: [], address: null, name: null, device: null, key_expiry: null, ...over,
});
const on = view({ phase: 'on', address: ADDRESS, tailnet: 'alex@example.com', name: 'steward.tail1234.ts.net' });
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

/** The manager's phone routes: /api/phone answers `now`, which the test moves on; every POST is noted. */
function world(start: PhoneProgress, laptop: boolean | null = null) {
  const w = { now: start, posts: [] as [string, unknown][], after: {} as Record<string, PhoneProgress> };
  const check: CheckStatus = { running: false, ask_laptop: false, data: { state: 'measured', rows: [], facts: { memory_gb: 8, cpus: 4, disk_free_gb: 100, laptop, gpu: null } } };
  const f = vi.fn(async (path: string, init?: RequestInit) => {
    if (init?.method === 'POST') { w.posts.push([path, init.body ? JSON.parse(init.body as string) : null]); w.now = w.after[path] ?? w.now; return json({}, 202); }
    if (path === '/api/phone') return json(w.now);
    if (path === '/api/machine-check') return json(check);
    return json({}, 404);
  });
  vi.stubGlobal('fetch', f);
  return { w, f };
}
const show = (props: Partial<React.ComponentProps<typeof Phone>> = {}) => render(<Phone pollMs={5} settingsPollMs={5} onClose={() => {}} {...props} />);
const lines = () => screen.queryAllByRole('listitem').map((li) => li.textContent);

describe('Reach it from your phone', () => {
  it('says what will happen, including the one restart and localhost, before anything starts', async () => {
    const { w } = world(view());
    w.after['/api/phone/on'] = view({ phase: 'starting' });          // the manager says it has begun as it answers
    show({ first: true });
    expect(screen.getByText('Step 5 of 6 · Optional')).toBeInTheDocument();
    expect(await screen.findByRole('heading', { level: 1, name: 'Reach it from your phone' })).toBeInTheDocument();
    expect(screen.getByText('Make your account in your browser first, then come back here.')).toBeInTheDocument();
    expect(await screen.findByText(/a free private network for your own devices/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Tailscale' })).toHaveAttribute('href', 'https://tailscale.com');
    expect(screen.getByText('Steward restarts once to take its new address. This computer keeps opening it at http://localhost:8420.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Not now' })).toBeInTheDocument();
    expect(w.posts).toEqual([]);                                   // nothing starts until Turn on
    fireEvent.click(screen.getByRole('button', { name: 'Turn on phone access' }));
    await vi.waitFor(() => expect(w.posts).toEqual([['/api/phone/on', null]]));
    expect(await screen.findByText('Starting Tailscale')).toBeInTheDocument();
  });

  it('has no step caption from Installed, and Back instead of Not now', async () => {
    world(view());
    const close = vi.fn();
    show({ onClose: close });
    expect(await screen.findByRole('button', { name: 'Turn on phone access' })).toBeInTheDocument();
    expect(screen.queryByText(/^Step \d of 6/)).toBeNull();
    expect(screen.queryByText('Make your account in your browser first, then come back here.')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Not now' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Back' }));
    expect(close).toHaveBeenCalledTimes(1);
  });

  it('keeps the account page link while it points back to the account', async () => {
    world(view());
    show({ first: true, accountHref: 'http://localhost:8420/setup#abc' });
    expect(await screen.findByRole('link', { name: 'If nothing opened, open your account page.' })).toHaveAttribute('href', 'http://localhost:8420/setup#abc');
  });

  it('shows the sign-in button only with a link from Tailscale, opening in a new tab', async () => {
    const { w, f } = world(view({ phase: 'sign_in', login_url: null }));
    show();
    expect(await screen.findByText('Starting Tailscale')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Sign in to Tailscale' })).toBeNull();
    w.now = view({ phase: 'sign_in', login_url: 'https://login.tailscale.com.evil.example/a/1a2b3c4d5e' });
    const asked = () => f.mock.calls.filter((c) => c[0] === '/api/phone').length;
    const seen = asked();
    await vi.waitFor(() => expect(asked()).toBeGreaterThan(seen + 1));     // it has asked again, and shown nothing
    expect(screen.queryByRole('link', { name: 'Sign in to Tailscale' })).toBeNull();
    w.now = view({ phase: 'sign_in', login_url: LOGIN });
    const link = await screen.findByRole('link', { name: 'Sign in to Tailscale' });
    expect(link).toHaveAttribute('href', LOGIN);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.getByText('It opens in a new tab. Sign in or make a free account there, then come back.')).toBeInTheDocument();
  });

  it('names a missing setting with its admin page and checks again', async () => {
    const { w, f } = world(view({ phase: 'settings', tailnet: 'alex@example.com', missing: ['magic_dns', 'https', 'approval'] }));
    show({ settingsPollMs: 600_000 });          // only Check again looks again, and then at the quick pace
    expect(await screen.findByText('Signed in to Tailscale as alex@example.com')).toBeInTheDocument();
    const rows = within(screen.getAllByRole('list')[1]!).getAllByRole('listitem');
    expect(rows.map((r) => r.textContent)).toEqual([
      "Turn on MagicDNS in Tailscale's admin console.", "Turn on HTTPS Certificates in Tailscale's admin console.", "Approve this device in Tailscale's admin console.",
    ]);
    expect(rows.map((r) => within(r).getByRole('link').getAttribute('href'))).toEqual([
      'https://login.tailscale.com/admin/dns', 'https://login.tailscale.com/admin/dns', 'https://login.tailscale.com/admin/machines',
    ]);
    w.now = view({ phase: 'settings', tailnet: 'alex@example.com', missing: ['approval'] });
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await vi.waitFor(() => expect(w.posts).toEqual([['/api/phone/check', null]]));
    await vi.waitFor(() => expect(screen.getAllByRole('list')[1]!.querySelectorAll('li')).toHaveLength(1));
    expect(f).toHaveBeenCalled();
  });

  it('stops on a numbered name, says another device is called steward, and links the admin console', async () => {
    const { w } = world(view({ phase: 'name_taken', tailnet: 'alex@example.com', device: 'steward-1' }));
    show();
    expect(await screen.findByText('Another device on your Tailscale network is already called steward, so this one is steward-1. It is probably your old computer.')).toBeInTheDocument();
    expect(screen.getByText(/To keep the address your phones know: in /)).toHaveTextContent(
      'To keep the address your phones know: in admin console, remove the old steward, then rename this one to steward. Then check again.');
    expect(screen.getByRole('link', { name: 'admin console' })).toHaveAttribute('href', 'https://login.tailscale.com/admin/machines');
    expect(screen.queryByText('Steward is on your network')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await vi.waitFor(() => expect(w.posts).toEqual([['/api/phone/check', null]]));
  });

  it('asks before using the numbered name and says what stops working', async () => {
    const { w } = world(view({ phase: 'name_taken', tailnet: 'alex@example.com', device: 'steward-1' }));
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Use steward-1 instead' }));
    const sheet = await screen.findByRole('dialog');
    expect(within(sheet).getByText('Passkeys made at the old address stop working, and anyone you invited needs a new invite.')).toBeInTheDocument();
    expect(w.posts).toEqual([]);
    fireEvent.click(within(sheet).getByRole('button', { name: 'Use steward-1 instead' }));
    await vi.waitFor(() => expect(w.posts).toEqual([['/api/phone/use-name', null]]));
  });

  it('shows the day Tailscale signs this computer out, and nothing when key expiry is off', async () => {
    const { w } = world({ ...on, device: 'steward', key_expiry: '2027-05-20' });
    show();
    expect(await screen.findByText(/Tailscale signs this computer out on May 20, 2027\./)).toHaveTextContent(
      'Tailscale signs this computer out on May 20, 2027. So phones keep working, turn off key expiry for steward in admin console.');
    expect(screen.getByText(/Tailscale signs this computer out/).querySelector('a')).toHaveAttribute('href', 'https://login.tailscale.com/admin/machines');
    w.now = { ...on, device: 'steward', key_expiry: null };
    cleanup();
    show();
    await screen.findByText('Steward is on your network');
    expect(screen.queryByText(/signs this computer out/)).toBeNull();
  });

  it('says a full disk is not a network problem when Tailscale could not be downloaded', async () => {
    world(view({ error: 'disk_full' }));
    show();
    expect(await screen.findByRole('alert')).toHaveTextContent('This computer ran out of disk space downloading Tailscale. Free some space, then try again.');
  });

  it('keeps each line once done, then shows the code and the address', async () => {
    const { w } = world(view({ phase: 'starting' }));
    show();
    expect(await screen.findByText('Starting Tailscale')).toBeInTheDocument();
    w.now = view({ phase: 'moving', tailnet: 'alex@example.com' });
    expect(await screen.findByText('Moving Steward to its new address')).toBeInTheDocument();
    expect(lines()).toEqual(['Starting Tailscale', 'Signed in to Tailscale as alex@example.com', 'Moving Steward to its new address']);
    w.now = on;
    expect(await screen.findByText('Steward is on your network')).toBeInTheDocument();
    expect(lines()).toEqual(['Starting Tailscale', 'Signed in to Tailscale as alex@example.com', 'Steward is on your network']);
    expect(await screen.findByRole('img', { name: "QR code for Steward's address" })).toBeInTheDocument();
    expect(screen.getByText('Scan with your phone')).toBeInTheDocument();
    expect(screen.getByText(ADDRESS)).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'On your phone' })).toBeInTheDocument();
    expect(screen.getByText(/After you sign in, Steward offers a passkey\./)).toBeInTheDocument();
    expect(screen.getByText("The first visit can take half a minute while Tailscale makes Steward's certificate.")).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Turn phone access off' })).toBeInTheDocument();
  });

  it('turning off asks first, says what stays, and offers to turn it on again', async () => {
    const { w } = world(on);
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Turn phone access off' }));
    const sheet = await screen.findByRole('dialog');
    expect(within(sheet).getByText('Turn phone access off?')).toBeInTheDocument();
    expect(within(sheet).getByText("Phones, and anyone you invited, can't reach Steward until it's on again. Steward restarts once.")).toBeInTheDocument();
    expect(w.posts).toEqual([]);
    fireEvent.click(within(sheet).getByRole('button', { name: 'Keep it on' }));
    expect(w.posts).toEqual([]);
    fireEvent.click(await screen.findByRole('button', { name: 'Turn phone access off' }));
    w.now = view();
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Turn phone access off' }));
    await vi.waitFor(() => expect(w.posts).toEqual([['/api/phone/off', null]]));
    expect(await screen.findByText(/Phone access is off\. Steward is at http:\/\/localhost:8420 only\. Its place on your Tailscale network is kept, so turning it on again needs no sign-in\./)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'admin console' })).toHaveAttribute('href', 'https://login.tailscale.com/admin/machines');
    const again = screen.getByRole('button', { name: 'Turn it on again' });
    expect(again).toBeInTheDocument();
    expect(document.activeElement).not.toBe(document.body);
    expect(again).toHaveFocus();
  });

  it('keeps focus off the page body while it turns off, on the list that says so', async () => {
    const { w } = world(on);
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Turn phone access off' }));
    w.now = view({ phase: 'turning_off' });                          // it stays working, so the list is what holds focus
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Turn phone access off' }));
    const item = await screen.findByText('Turning phone access off');
    await vi.waitFor(() => expect(item.closest('ul')).toHaveFocus());
    expect(document.activeElement).not.toBe(document.body);
  });

  it('offers Turn phone access off while it waits on the sign-in, and turns it off without asking, since nothing reaches it yet', async () => {
    const { w } = world(view({ phase: 'sign_in', login_url: LOGIN }));
    w.after['/api/phone/off'] = view();
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Turn phone access off' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await vi.waitFor(() => expect(w.posts).toEqual([['/api/phone/off', null]]));
    expect(await screen.findByText('Phone access is off. Steward is at http://localhost:8420 only.')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'admin console' })).toBeNull();      // it never joined the network
    expect(await screen.findByRole('button', { name: 'Turn it on again' })).toHaveFocus();
  });

  it('offers Turn phone access off while it waits on a setting, and says its place on the network is kept', async () => {
    const { w } = world(view({ phase: 'settings', tailnet: 'alex@example.com', missing: ['https'] }));
    w.after['/api/phone/off'] = view();
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Turn phone access off' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await vi.waitFor(() => expect(w.posts).toEqual([['/api/phone/off', null]]));
    expect(await screen.findByText(/^Phone access is off\. Steward is at http:\/\/localhost:8420 only\. Its place on your Tailscale network is kept/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'admin console' })).toHaveAttribute('href', 'https://login.tailscale.com/admin/machines');
  });

  it('a sign-in that expired while on keeps the code and Turn off, which asks first', async () => {
    const { w } = world(view({ phase: 'sign_in', login_url: LOGIN, address: ADDRESS, tailnet: 'alex@example.com', name: 'steward.tail1234.ts.net' }));
    show();
    expect(await screen.findByRole('link', { name: 'Sign in to Tailscale' })).toHaveAttribute('href', LOGIN);
    expect(await screen.findByRole('img', { name: "QR code for Steward's address" })).toBeInTheDocument();
    expect(screen.getByText(ADDRESS)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Turn phone access off' }));
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    expect(w.posts).toEqual([]);
    w.after['/api/phone/off'] = view();
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Turn phone access off' }));
    await vi.waitFor(() => expect(w.posts).toEqual([['/api/phone/off', null]]));
    expect(await screen.findByText('Phone access is off. Steward is at http://localhost:8420 only.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'admin console' })).toBeInTheDocument();
  });

  it.each([
    ['starting', view({ phase: 'starting' })],
    ['sign_in', view({ phase: 'sign_in', login_url: LOGIN })],
    ['settings', view({ phase: 'settings', tailnet: 'alex@example.com', missing: ['magic_dns'] })],
  ])('in the first run, Not now stays while it is %s, and turns the half-on run off before going on', async (_, start) => {
    const { w } = world(start);
    const close = vi.fn();
    show({ first: true, onClose: close });
    fireEvent.click(await screen.findByRole('button', { name: 'Not now' }));
    await vi.waitFor(() => expect(close).toHaveBeenCalledTimes(1));
    expect(w.posts).toEqual([['/api/phone/off', null]]);
    expect(screen.queryByRole('button', { name: 'Done' })).toBeNull();
  });

  it('in the first run, Not now while it moves goes on and leaves the move running', async () => {
    const { w } = world(view({ phase: 'moving', address: ADDRESS, tailnet: 'alex@example.com' }));
    const close = vi.fn();
    show({ first: true, onClose: close });
    fireEvent.click(await screen.findByRole('button', { name: 'Not now' }));
    expect(close).toHaveBeenCalledTimes(1);
    expect(w.posts).toEqual([]);
  });

  it('opens on the question about turning it off when asked to', async () => {
    world(on);
    show({ openOff: true });
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
  });

  it('offers to move to a new name and says what it costs', async () => {
    const { w } = world(view({ phase: 'renamed', address: ADDRESS, name: 'house.tail1234.ts.net', tailnet: 'alex@example.com' }));
    show();
    expect(await screen.findByText("Steward's name on your Tailscale network is now house.tail1234.ts.net. Passkeys made at the old address stop working. Move Steward to the new name?")).toBeInTheDocument();
    expect(w.posts).toEqual([]);                                   // offered, never moved on its own
    w.after['/api/phone/move'] = view({ phase: 'moving', address: ADDRESS, tailnet: 'alex@example.com' });
    fireEvent.click(screen.getByRole('button', { name: 'Move it' }));
    await vi.waitFor(() => expect(w.posts).toEqual([['/api/phone/move', { name: 'house.tail1234.ts.net' }]]));
    expect(await screen.findByText('Moving Steward to its new address')).toBeInTheDocument();
  });

  it.each((Object.keys(PHONE_ERRORS) as PhoneError[]).filter((code) => code !== 'waited'))('says the words for %s, with Try again', async (code) => {
    const { w } = world(view({ error: code }));
    show();
    expect(await screen.findByRole('alert')).toHaveTextContent(PHONE_ERRORS[code]);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await vi.waitFor(() => expect(w.posts).toEqual([['/api/phone/on', null]]));
  });

  it('says a wait nobody came back to turned phone access off, with Turn it on again to undo it', async () => {
    const { w } = world(view({ error: 'waited' }));
    show();
    expect(await screen.findByRole('alert')).toHaveTextContent('Phone access waited 30 minutes with this window unused, then turned itself off. Nothing else changed.');
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Turn it on again' }));
    await vi.waitFor(() => expect(w.posts).toEqual([['/api/phone/on', null]]));
  });

  it('says which change it waits for once signed in, and carries on when that is done', async () => {
    const { w } = world(view({ phase: 'waiting', tailnet: 'alex@example.com', busy: 'update' }));
    show();
    expect(await screen.findByText("An update is running. Phone access carries on when it's done.")).toBeInTheDocument();
    expect(lines()).toContain('Signed in to Tailscale as alex@example.com');
    w.now = view({ phase: 'moving', tailnet: 'alex@example.com', address: ADDRESS, name: 'steward.tail1234.ts.net' });
    await vi.waitFor(() => expect(screen.queryByText(/Phone access carries on/)).toBeNull());
  });

  it('says a restore didn\'t finish, not that one runs, when that is what it waits for', async () => {
    world(view({ phase: 'waiting', tailnet: 'alex@example.com', unfinished: 'restore' }));
    show();
    expect(await screen.findByText("A restore didn't finish. Phone access carries on once it's finished.")).toBeInTheDocument();
    expect(screen.queryByText(/is running/)).toBeNull();
  });

  it.each([['restore', 'Finish the restore'], ['update', 'Finish the update']])('offers to finish the %s it waits for, beside the line', async (who, name) => {
    const { w } = world(view({ phase: 'waiting', tailnet: 'alex@example.com', unfinished: who }));
    w.after[`/api/${who}/resume`] = view({ phase: 'waiting', tailnet: 'alex@example.com', busy: who });
    show();
    const line = await screen.findByText(/didn't finish\. Phone access carries on once it's finished\./);
    const finish = screen.getByRole('button', { name });
    expect(screen.getAllByRole('button', { name: /^Finish/ })).toHaveLength(1);
    expect(line.closest('ul')!.nextElementSibling).toContainElement(finish);         // right after the line
    fireEvent.click(finish);
    await vi.waitFor(() => expect(w.posts).toEqual([[`/api/${who}/resume`, null]]));
    expect(await screen.findByText(/is running\. Phone access carries on when it's done\./)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Finish/ })).toBeNull();
    expect(screen.queryAllByText(/is running/)).toHaveLength(1);                       // its own line says so, once
  });

  it('offers no Finish while it waits for a run that holds the claim', async () => {
    world(view({ phase: 'waiting', tailnet: 'alex@example.com', busy: 'restore', unfinished: 'restore' }));
    show();
    expect(await screen.findByText("A restore is running. Phone access carries on when it's done.")).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Finish/ })).toBeNull();
  });

  it('shows the laptop line only on a laptop', async () => {
    world(on, true);
    const first = show();
    expect(await screen.findByText(/This is a laptop, so Steward sleeps when it does\./)).toBeInTheDocument();
    first.unmount();
    world(on, false);
    show();
    await screen.findByText('Steward is on your network');
    expect(screen.queryByText(/This is a laptop/)).toBeNull();
  });
});

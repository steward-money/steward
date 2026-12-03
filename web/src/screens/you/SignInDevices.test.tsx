import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { callsTo, expectRemovalSaid, reply, stubFetch, wrap } from '../../test-utils';
import SignInDevices from './SignInDevices';

afterEach(() => vi.unstubAllGlobals());
const ME = { user: { id: 1, username: 'jr', display_name: 'JR', email: 'jr@example.com' }, session: { id: 10, device_label: 'JR’s laptop', created_at: '2026-10-01T00:00:00Z' }, books: [] };
const USERS = { users: [{ id: 1, username: 'jr', display_name: 'JR', can_reset: false }, { id: 2, username: 'sam', display_name: 'Sam', can_reset: true }] };
const PASSKEYS = { passkeys: [{ id: 4, label: 'iPhone', created_at: '2026-10-02T00:00:00Z' }] };
const SESSIONS = { sessions: [
  { id: 10, device_label: 'JR’s laptop', created_at: '2026-10-01T00:00:00Z', last_seen_at: '2026-10-25T00:00:00Z' },
  { id: 11, device_label: 'iPhone', created_at: '2026-10-02T00:00:00Z', last_seen_at: '2026-10-24T00:00:00Z' }] };
const ADDRESS = 'https://steward.tail1234.ts.net';
const ROUTES = { '/api/auth/me': ME, '/api/users': USERS, '/api/auth/passkeys': PASSKEYS, '/api/auth/sessions': SESSIONS,
  '/api/auth/passkeys/here': { here: true, address: ADDRESS } };

describe('Sign-in and devices', () => {
  it('a passkey-only person sees how to get back in, and no password form', async () => {
    stubFetch({ ...ROUTES, '/api/auth/me': { ...ME, user: { ...ME.user, password: false } } });
    wrap(<SignInDevices />);
    expect(await screen.findByText('You sign in with a passkey. If you lose this phone, ask a manager to invite you again.')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Change my password' })).toBeNull();
    expect(screen.queryByLabelText('Current password')).toBeNull();
    expect(await screen.findByRole('button', { name: 'Remove iPhone' })).toBeInTheDocument();
  });
  it('shows "No email address" and adds one with the current password', async () => {
    let email: string | null = null;
    const fetchMock = stubFetch({ ...ROUTES, '/api/auth/me': () => reply({ ...ME, user: { ...ME.user, email } }),
      'PATCH /api/auth/me': (_url, init) => { email = (JSON.parse(String(init.body)) as { email: string }).email; return reply({ user: { ...ME.user, email } }); } });
    wrap(<SignInDevices />);
    expect(await screen.findByText('No email address')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Change' }));
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'jr@example.com' } });
    expect(screen.getByText('Only used if you turn on email alerts later.')).toBeInTheDocument();
    fireEvent.change(screen.getAllByLabelText('Your password')[0]!, { target: { value: 'pw-one-two-3' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(callsTo(fetchMock, 'PATCH', '/api/auth/me')[0]?.body).toEqual({ email: 'jr@example.com', current_password: 'pw-one-two-3' }));
    expect(await screen.findByText('jr@example.com')).toBeInTheDocument();
    expect(screen.getByText('Your email is saved.')).toBeInTheDocument();
  });
  it('removing a passkey asks first and says the password still works', async () => {
    const fetchMock = stubFetch({ ...ROUTES, 'DELETE /api/auth/passkeys/4': () => new Response(null, { status: 204 }) });
    wrap(<SignInDevices />);
    fireEvent.click(await screen.findByRole('button', { name: 'Remove iPhone' }));
    const ask = screen.getByRole('dialog', { name: 'Remove the passkey iPhone?' });
    expect(within(ask).getByText('That device can no longer sign in with its passkey. Your password still works everywhere, and nothing is signed out.')).toBeInTheDocument();
    expect(callsTo(fetchMock, 'DELETE', '/api/auth/passkeys')).toHaveLength(0);
    fireEvent.click(within(ask).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Remove iPhone' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(callsTo(fetchMock, 'DELETE', '/api/auth/passkeys/4')).toHaveLength(1));
  });
  it('after removing a passkey, tells this device which passkeys still sign in (issue #13)', async () => {
    const accepted = { rp_id: 'nas.example.ts.net', user_id: 'MQ', credential_ids: ['Y3JlZC0y'] };
    const signalAllAcceptedCredentials = vi.fn(async () => undefined);
    vi.stubGlobal('PublicKeyCredential', Object.assign(function PublicKeyCredential() {}, { signalAllAcceptedCredentials }));
    stubFetch({ ...ROUTES, 'DELETE /api/auth/passkeys/4': () => reply({ accepted }) });
    wrap(<SignInDevices />);
    fireEvent.click(await screen.findByRole('button', { name: 'Remove iPhone' }));
    expect(signalAllAcceptedCredentials).not.toHaveBeenCalled();
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(signalAllAcceptedCredentials).toHaveBeenCalledWith(
      { rpId: 'nas.example.ts.net', userId: 'MQ', allAcceptedCredentialIds: ['Y3JlZC0y'] }));
  });
  it('signing out another device asks first and says the other devices stay', async () => {
    const fetchMock = stubFetch({ ...ROUTES, 'DELETE /api/auth/sessions/11': () => new Response(null, { status: 204 }) });
    wrap(<SignInDevices />);
    fireEvent.click(await screen.findByRole('button', { name: 'Sign out, iPhone' }));
    const ask = screen.getByRole('dialog', { name: 'Sign out iPhone?' });
    expect(within(ask).getByText('That device is signed out now and needs your password or a passkey to get back in. This device and your other devices stay signed in.')).toBeInTheDocument();
    expect(callsTo(fetchMock, 'DELETE', '/api/auth/sessions')).toHaveLength(0);
    fireEvent.click(within(ask).getByRole('button', { name: 'Sign out' }));
    await waitFor(() => expect(callsTo(fetchMock, 'DELETE', '/api/auth/sessions/11')).toHaveLength(1));
  });
  it('after removing a passkey, says which and keeps focus on the list (THO-1)', async () => {
    let passkeys = PASSKEYS;
    stubFetch({ ...ROUTES, '/api/auth/passkeys': () => reply(passkeys),
      'DELETE /api/auth/passkeys/4': () => { passkeys = { passkeys: [] }; return new Response(null, { status: 204 }); } });
    wrap(<SignInDevices />);
    const button = await screen.findByRole('button', { name: 'Remove iPhone' });
    button.focus();
    fireEvent.click(button);
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Remove' }));
    await expectRemovalSaid('Removed the passkey iPhone.', () => screen.getByRole('heading', { name: 'Passkeys' }));
  });
  it('after signing out another device, says which and keeps focus on the list (THO-1)', async () => {
    let sessions = SESSIONS;
    stubFetch({ ...ROUTES, '/api/auth/sessions': () => reply(sessions),
      'DELETE /api/auth/sessions/11': () => { sessions = { sessions: [SESSIONS.sessions[0]] }; return new Response(null, { status: 204 }); } });
    wrap(<SignInDevices />);
    const button = await screen.findByRole('button', { name: 'Sign out, iPhone' });
    button.focus();
    fireEvent.click(button);
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Sign out' }));
    await expectRemovalSaid('Signed out iPhone.', () => screen.getByRole('heading', { name: 'Signed-in devices' }));
  });
  it('signing out this device asks first and says the other devices stay signed in', async () => {
    const fetchMock = stubFetch({ ...ROUTES, 'POST /api/auth/logout': () => new Response(null, { status: 204 }) });
    wrap(<SignInDevices />);
    fireEvent.click(await screen.findByRole('button', { name: 'Sign out, JR’s laptop' }));
    const ask = screen.getByRole('dialog', { name: 'Sign out of this device?' });
    expect(within(ask).getByText("You'll need your password or a passkey to sign in here again. Your other devices stay signed in.")).toBeInTheDocument();
    expect(callsTo(fetchMock, 'POST', '/api/auth/logout')).toHaveLength(0);
    fireEvent.click(within(ask).getByRole('button', { name: 'Sign out' }));
    await waitFor(() => expect(callsTo(fetchMock, 'POST', '/api/auth/logout')).toHaveLength(1));
  });
  it('a changed password says passkeys still sign in, so one someone else added gets removed', async () => {
    stubFetch({ ...ROUTES, 'POST /api/auth/password': {} });
    wrap(<SignInDevices />);
    fireEvent.change(await screen.findByLabelText('Current password'), { target: { value: 'old-pass-word-1' } });
    fireEvent.change(screen.getByLabelText('New password'), { target: { value: 'new-pass-word-2' } });
    fireEvent.change(screen.getByLabelText('New password again'), { target: { value: 'new-pass-word-2' } });
    fireEvent.click(screen.getByRole('button', { name: 'Change my password' }));
    expect(await screen.findByText("Your password is changed. Other devices were signed out. Passkeys still sign in, so remove any you don't recognize.")).toBeInTheDocument();
  });
  it('is a page of its own with the sign-in controls', async () => {
    stubFetch(ROUTES);
    wrap(<SignInDevices />);
    expect(screen.getByRole('heading', { level: 1, name: 'Sign-in and devices' })).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Change my password' })).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Add this device' })).toBeInTheDocument();
  });
  // Project 5: a passkey binds to Steward's address, so the PC at localhost (once the address is the phone's) says
  // where to add one instead, and still lists and removes the ones there are.
  it('says where passkeys are added when this address cannot make one, and still lists them', async () => {
    const fetchMock = stubFetch({ ...ROUTES, '/api/auth/passkeys/here': { here: false, address: ADDRESS },
      'DELETE /api/auth/passkeys/4': () => new Response(null, { status: 204 }) });
    wrap(<SignInDevices />);
    expect(await screen.findByText(`Add passkeys at ${ADDRESS}, on the device that will use them.`)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add this device' })).toBeNull();
    fireEvent.click(await screen.findByRole('button', { name: 'Remove iPhone' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(callsTo(fetchMock, 'DELETE', '/api/auth/passkeys/4')).toHaveLength(1));
  });
});

import { fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { callsTo, reply, stubFetch, wrapBook } from '../../test-utils';
import type { WelcomeState } from './api';
import { People } from './People';

afterEach(() => { vi.unstubAllGlobals(); sessionStorage.clear(); });
const state = (address: string | null): WelcomeState => ({
  kind: 'first_run', seen: false, inviter: null, money: { in: false, linked: false, accounts: 0, rows: 0 }, waiting: 0, zone_needed: false,
  spare_key: { can_save: false, shown_at: null }, step: 'money', phone: { address }, pdf: { reads: true },
});
// Built when asked: the suite fixes the clock after this file loads.
const members = () => ({ members: [
  { user_id: 1, username: 'alex', display_name: 'Alex', email: 'alex@example.com', role: 'manager', can_invite_again: false },
  { status: 'Invited', join_id: '9', display_name: 'Kit', role: 'viewer', expires_at: new Date(Date.now() + 3600_000).toISOString(), again: false }] });
const mount = (address: string | null, go = vi.fn()) => {
  const r = wrapBook(<People state={state(address)} go={go} />, {}, '/b/ours/welcome?step=people');
  return { go, ...r };
};

describe("Who's in it", () => {
  it('lists members and open links, and invites someone', async () => {
    stubFetch({ '/api/books/ours/members': () => reply(members()) });
    const { go } = mount('https://steward-1.tail1234.ts.net');
    expect(await screen.findByRole('heading', { name: "Who's in it" })).toBeInTheDocument();
    expect(screen.getByText('Anyone who should have their own sign-in.')).toBeInTheDocument();
    expect(await screen.findByText('Alex')).toBeInTheDocument();
    expect(screen.getByText('Manager')).toBeInTheDocument();
    expect(screen.getByText('Kit')).toBeInTheDocument();
    expect(screen.getByText(/^Invited · works until (today|tomorrow) at /)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^New link/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Invite someone' }));
    expect(await screen.findByRole('dialog', { name: 'First, share Steward in Tailscale' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(go).toHaveBeenCalledWith('money');
  });

  it('without phone access says so, points to the setup window when it opened Steward, and offers no invite', async () => {
    stubFetch({ '/api/books/ours/members': () => reply(members()) });
    const first = mount(null);
    await screen.findByText('Alex');
    expect(screen.getByText('Inviting someone needs phone access first.')).toBeInTheDocument();
    const how = screen.getByRole('link', { name: 'How to reach Steward from a phone' });
    expect(how).toHaveAttribute('href', 'https://github.com/steward-money/steward/blob/main/docs/guides/access.md#phone-access-from-stewards-setup-window');
    expect(screen.queryByText("Turn it on in Steward's setup window.")).toBeNull();
    expect(screen.queryByRole('button', { name: 'Invite someone' })).toBeNull();
    first.unmount();
    sessionStorage.setItem('steward-setup-steps', 'manager');
    mount(null);
    expect(await screen.findByText("Turn it on in Steward's setup window.")).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'How to reach Steward from a phone' })).toBeNull();
  });

  it('cancelling a link leaves a line that says so', async () => {
    const f = stubFetch({ '/api/books/ours/members': () => reply(members()), 'DELETE /api/books/ours/join-links/9': () => new Response(null, { status: 204 }) });
    mount('https://steward-1.tail1234.ts.net');
    fireEvent.click(await screen.findByRole('button', { name: /^Cancel link/ }));
    expect(await screen.findByText("Kit's link is cancelled. Make a new one any time.")).toBeInTheDocument();
    expect(callsTo(f, 'DELETE', '/api/books/ours/join-links/9')).toHaveLength(1);
  });
});

import { fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { callsTo, reply, stubFetch, wrapBook } from '../../test-utils';
import JoinSheet from './JoinSheet';

afterEach(() => vi.unstubAllGlobals());
const ADDRESS = 'https://steward-1.tail1234.ts.net';
const TOKEN = 'tok-' + 'a'.repeat(20);
const LINK = `${ADDRESS}/join#${TOKEN}`;
const SOON = () => new Date(Date.now() + 3600_000).toISOString();
const made = (over: object = {}) => reply({ id: 4, link: LINK, expires_at: SOON(), name: 'Kit', role: 'viewer', again: false, ...over }, 201);
const mount = (props: Partial<Parameters<typeof JoinSheet>[0]> = {}) => {
  const onDone = vi.fn();
  const onClose = vi.fn();
  wrapBook(<JoinSheet slug="ours" address={ADDRESS} onClose={onClose} onDone={onDone} {...props} />, {}, '/b/ours/settings/members');
  return { onDone, onClose };
};

describe('the invite sheet', () => {
  it('leads with sharing in Tailscale, linked, then asks for a name and a role, then shows the code and the link', async () => {
    const f = stubFetch({ 'POST /api/books/ours/join-links': () => made() });
    const { onDone } = mount();
    const sheet = await screen.findByRole('dialog', { name: 'First, share Steward in Tailscale' });
    expect(within(sheet).getByText(/Their phone needs to reach Steward\./)).toBeInTheDocument();
    const share = within(sheet).getByRole('link', { name: 'Share this device' });
    expect(share).toHaveAttribute('href', 'https://tailscale.com/kb/1084/sharing');
    expect(share).toHaveAttribute('target', '_blank');
    expect(share).toHaveAttribute('rel', expect.stringContaining('noopener'));
    expect(within(sheet).getByRole('link', { name: 'Tailscale' })).toHaveAttribute('href', 'https://tailscale.com');
    expect(within(sheet).getByRole('link', { name: 'admin console' })).toHaveAttribute('href', 'https://login.tailscale.com/admin/machines');
    expect(within(sheet).getAllByRole('listitem')).toHaveLength(3);
    fireEvent.click(within(sheet).getByRole('button', { name: 'Next' }));

    const who = screen.getByRole('dialog');
    expect(within(who).getByLabelText('Role')).toHaveValue('viewer');
    expect(within(who).getByText('Viewers see everything and change nothing.')).toBeInTheDocument();
    const make = within(who).getByRole('button', { name: 'Make the link' });
    expect(make).toBeDisabled();
    fireEvent.change(within(who).getByLabelText('Their name'), { target: { value: 'Kit' } });
    fireEvent.click(make);

    const link = await screen.findByRole('dialog', { name: 'Invite Kit' });
    expect(callsTo(f, 'POST', '/api/books/ours/join-links')[0].body).toEqual({ name: 'Kit', role: 'viewer' });
    expect(within(link).getByText('Kit opens it on their phone, picks a name and adds a passkey. No password needed.')).toBeInTheDocument();
    expect(within(link).getByRole('img', { name: 'QR code for the invite link' })).toBeInTheDocument();
    expect(within(link).getByDisplayValue(LINK)).toHaveAttribute('readonly');
    expect(within(link).getByRole('button', { name: 'Copy link' })).toBeInTheDocument();
    fireEvent.click(within(link).getByRole('button', { name: 'Done' }));
    expect(onDone).toHaveBeenCalledWith("Kit's link is ready.");
  });

  it('names the device from the address', async () => {
    mount();
    expect(await screen.findByText(/find steward-1\./)).toBeInTheDocument();
  });

  it('says the link works once and until when, and why it may not open', async () => {
    stubFetch({ 'POST /api/books/ours/join-links': () => made() });
    mount({ start: { name: 'Kit', role: 'viewer' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Make the link' }));
    expect(await screen.findByText(/^Works once, until (today|tomorrow) at /)).toBeInTheDocument();
    expect(screen.getByText("If it doesn't open on their phone, the Tailscale share isn't finished yet.")).toBeInTheDocument();
  });

  it('inviting again asks for your password, says it cannot be undone, and skips the sharing step', async () => {
    const f = stubFetch({ 'POST /api/books/ours/members/3/join-link': () => made({ name: 'Vee', again: true }) });
    const { onDone } = mount({ again: { userId: 3, name: 'Vee' } });
    const sheet = await screen.findByRole('dialog', { name: 'Invite Vee again?' });
    expect(within(sheet).getByText("Vee's passkeys stop working and Vee is signed out everywhere, now. This can't be undone. The link adds a passkey on their new phone.")).toBeInTheDocument();
    expect(screen.queryByText('First, share Steward in Tailscale')).toBeNull();
    const go = within(sheet).getByRole('button', { name: 'Invite again' });
    expect(go).toBeDisabled();
    expect(within(sheet).getByRole('button', { name: 'Keep things as they are' })).toBeInTheDocument();
    fireEvent.change(within(sheet).getByLabelText('Your password'), { target: { value: 'hunter2hunter2' } });
    fireEvent.click(go);
    expect(await screen.findByRole('dialog', { name: 'Invite Vee' })).toBeInTheDocument();
    expect(callsTo(f, 'POST', '/api/books/ours/members/3/join-link')[0].body).toEqual({ current_password: 'hunter2hunter2' });
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    expect(onDone).toHaveBeenCalledWith('Vee is invited again.');
  });

  it('shows a refused password beside the field and leaves everything as it was', async () => {
    stubFetch({ 'POST /api/books/ours/members/3/join-link': () => reply({ error: 'That password is not right.', field: 'current_password' }, 403) });
    mount({ again: { userId: 3, name: 'Vee' } });
    fireEvent.change(await screen.findByLabelText('Your password'), { target: { value: 'nope' } });
    fireEvent.click(screen.getByRole('button', { name: 'Invite again' }));
    expect(await screen.findByText('That password is not right.')).toBeInTheDocument();
    expect(screen.getByRole('dialog', { name: 'Invite Vee again?' })).toBeInTheDocument();
  });

  it('keeps the token only in the link it shows', async () => {
    const set = vi.spyOn(Storage.prototype, 'setItem');
    stubFetch({ 'POST /api/books/ours/join-links': () => made() });
    mount({ start: { name: 'Kit', role: 'viewer' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Make the link' }));
    await screen.findByDisplayValue(LINK);
    expect(set.mock.calls.some((c) => String(c[0]).includes(TOKEN) || String(c[1]).includes(TOKEN))).toBe(false);
    expect(JSON.stringify(Object.entries(localStorage)) + JSON.stringify(Object.entries(sessionStorage))).not.toContain(TOKEN);
    set.mockRestore();
  });
});

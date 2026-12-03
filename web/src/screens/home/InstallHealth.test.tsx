import { fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { callsTo, reply, stubFetch, wrapBook } from '../../test-utils';
import { InstallHealth } from './InstallHealth';

afterEach(() => vi.unstubAllGlobals());

const SPARE = { key: 'spare_key', text: "Your spare key isn't saved yet. If this computer is lost or Docker Desktop is reset, a backup can't be opened without it.", action: 'spare_key', link: null, link_text: null, can_wait: true };
const UPDATE = { key: 'update', text: 'Steward 0.3.0 is out.', action: 'window', link: 'https://github.com/steward-money/steward/releases/tag/v0.3.0', link_text: "What's new", can_wait: true };
const INSIDE = { key: 'backups_inside', text: "Backups are kept inside Docker, beside your books. Choose a folder in Steward's setup window.", action: 'window', link: null, link_text: null, can_wait: false };
const PHONE = { key: 'phone', text: "When Steward's setup window last looked, Tailscale was due to sign this computer out on December 20. Phones stop reaching Steward then, unless key expiry is turned off for steward in Tailscale's admin console. The setup window's Reach it from your phone step reads the date again.", action: 'window', link: 'https://login.tailscale.com/admin/machines', link_text: "Tailscale's admin console", can_wait: false };
const card = (lines: unknown[], here = true) => ({ managed: true, here, lines });

describe('The card on Home for whoever looks after Steward', () => {
  it('shows nothing when there is nothing to say, and nothing to someone who does not manage the install', async () => {
    const f = stubFetch({ '/api/install-health': card([]) });
    const { container } = wrapBook(<InstallHealth />);
    await waitFor(() => expect(callsTo(f, 'GET', '/api/install-health')).toHaveLength(1));
    expect(container).toBeEmptyDOMElement();
    vi.unstubAllGlobals();
    stubFetch({ '/api/install-health': () => reply({ error: 'Only a manager of the household can see this.' }, 404) });
    const other = wrapBook(<InstallHealth />);
    await waitFor(() => expect(screen.queryByText('Looking after Steward')).toBeNull());
    expect(other.container).toBeEmptyDOMElement();
  });

  it('says a newer release is out, links what is new, and says how to open the setup window', async () => {
    stubFetch({ '/api/install-health': card([UPDATE]) });
    wrapBook(<InstallHealth />);
    expect(await screen.findByRole('heading', { name: 'Looking after Steward' })).toBeInTheDocument();
    expect(screen.getByText(/Steward 0\.3\.0 is out\./)).toBeInTheDocument();
    const link = screen.getByRole('link', { name: "What's new" });
    expect(link).toHaveAttribute('href', UPDATE.link);
    expect(link).toHaveAttribute('target', '_blank');
    expect(screen.getByText('How to open it')).toBeInTheDocument();
  });

  it('offers to save the spare key at this computer, and says where to save it from a phone', async () => {
    stubFetch({ '/api/install-health': card([SPARE], true) });
    wrapBook(<InstallHealth />);
    expect(await screen.findByRole('link', { name: 'Save it' })).toHaveAttribute('href', expect.stringContaining('/settings/spare-key'));
    vi.unstubAllGlobals();
    stubFetch({ '/api/install-health': card([SPARE], false) });
    wrapBook(<InstallHealth />);
    expect(await screen.findByText('Save it at the computer Steward runs on.')).toBeInTheDocument();
  });

  it('puts the spare key off for a month and offers Undo, which brings the line back', async () => {
    let lines: unknown[] = [SPARE];
    const f = stubFetch({
      '/api/install-health': () => reply(card(lines)),
      'PUT /api/install-health/later': (_u, init) => { lines = JSON.parse(String(init.body)).later ? [] : [SPARE]; return reply(card(lines)); },
    });
    wrapBook(<InstallHealth />);
    fireEvent.click(await screen.findByRole('button', { name: 'Remind me later' }));
    expect(await screen.findByText("I'll remind you in a month.")).toBeInTheDocument();
    expect(callsTo(f, 'PUT', '/api/install-health/later')[0].body).toEqual({ key: 'spare_key', later: true });
    expect(screen.queryByText(/Your spare key isn't saved yet/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
    expect(await screen.findByText(/Your spare key isn't saved yet/)).toBeInTheDocument();
    expect(callsTo(f, 'PUT', '/api/install-health/later')[1].body).toEqual({ key: 'spare_key', later: false });
  });

  it('puts an update off with Got it', async () => {
    stubFetch({ '/api/install-health': card([UPDATE]), 'PUT /api/install-health/later': card([]) });
    wrapBook(<InstallHealth />);
    fireEvent.click(await screen.findByRole('button', { name: 'Got it' }));
    expect(await screen.findByText('Hidden until the next release.')).toBeInTheDocument();
  });

  it('offers no way to put off backups inside Docker or a sign-out', async () => {
    stubFetch({ '/api/install-health': card([PHONE, INSIDE]) });
    wrapBook(<InstallHealth />);
    expect(await screen.findByText(/Tailscale was due to sign this computer out/)).toBeInTheDocument();
    expect(screen.getByText(/kept inside Docker/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /later|got it/i })).toBeNull();
    expect(screen.getByRole('link', { name: "Tailscale's admin console" })).toHaveAttribute('href', PHONE.link);
    expect(screen.getByTestId('install-health-phone').querySelector('details summary')).toHaveTextContent('How to open it');
    const para = screen.getByTestId('install-health-phone').querySelector('p')!;
    expect(para.textContent!.split("Tailscale's admin console")).toHaveLength(2);
    expect(para.textContent).toMatch(/turned off for steward in Tailscale's admin console\. The setup window's Reach it from your phone step reads the date again\.$/);
  });

  it('uses no warning colour, mark or cheer', async () => {
    stubFetch({ '/api/install-health': card([PHONE, INSIDE, SPARE, UPDATE]) });
    const { container } = wrapBook(<InstallHealth />);
    await screen.findByRole('heading', { name: 'Looking after Steward' });
    expect(container.querySelector('[class*="warn"], [class*="danger"], [class*="alert"], [role="alert"], svg')).toBeNull();
    expect(container.textContent).not.toContain('!');
  });
});

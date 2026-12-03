import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ManagerApp } from './ManagerApp';
import { setManagerToken } from './api';

// Starting holds Started for a moment before it moves on; here it moves on at once, so the first run's way through
// the later screens is what is looked at.
vi.mock('./screens/Starting', () => ({ Starting: ({ onDone }: { onDone: () => void }) => <button type="button" onClick={onDone}>Starting done</button> }));

const CODE = 'a'.repeat(43);
const base = { tag: 'v0.1.2', docker: true, download_bytes: 1000, running: false, existing: { own: false, foreign: [] } };
afterEach(() => { vi.unstubAllGlobals(); setManagerToken(null); });

describe('the first run, through to phone access', () => {
  it('goes Start, This computer, then phone access with the account page above it, then Steward', async () => {
    const link = 'http://localhost:8420/setup#abc';
    vi.stubGlobal('open', vi.fn());
    let own = false;
    vi.stubGlobal('fetch', vi.fn(async (path: string) => {
      if (path === '/api/start') own = true;
      const body = path === '/api/state' ? { ...base, running: true, existing: { own, foreign: [] }, phone: { on: false, address: null } }
        : path === '/api/machine-check' ? { running: false, data: { state: 'measured', rows: [] }, ask_laptop: false }
        : path === '/api/setup-link' ? { link }
        : path === '/api/phone' ? { phase: 'off', error: null, login_url: null, tailnet: null, missing: [], address: null, name: null }
        : {};
      return new Response(JSON.stringify(body), { status: 200 });
    }));
    render(<ManagerApp token={CODE} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Start' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Starting done' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Continue' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Reach it from your phone' })).toBeInTheDocument();
    expect(screen.getByText('Step 5 of 6 · Optional')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'If nothing opened, open your account page.' })).toHaveAttribute('href', link);
    fireEvent.click(await screen.findByRole('button', { name: 'Not now' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Steward' })).toBeInTheDocument();
  });

  it('Start again from Steward goes to This computer and stays there after Continue', async () => {
    vi.stubGlobal('open', vi.fn());
    vi.stubGlobal('fetch', vi.fn(async (path: string) => new Response(JSON.stringify(
      path === '/api/state' ? { ...base, running: false, existing: { own: true, foreign: [] } }
        : path === '/api/machine-check' ? { running: false, data: { state: 'measured', rows: [] }, ask_laptop: false }
        : path === '/api/setup-link' ? { already: true }
        : { enabled: true, checking: false, by_hand: false, notice: null, phase: null }), { status: 200 })));
    render(<ManagerApp token={CODE} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Start again' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Starting done' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Continue' }));
    expect(await screen.findByText(/Steward already has an account\./)).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: 'This computer' })).toBeInTheDocument();
  });
});

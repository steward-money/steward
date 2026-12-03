import { QueryClient } from '@tanstack/react-query';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../api/client';
import type { Here } from './here';
import { reply, stubFetch, wrap } from '../test-utils';

vi.mock('./passkeys', async (orig) => ({
  ...(await orig<typeof import('./passkeys')>()),
  supported: () => true,
  offerPasskeysInAutofill: vi.fn(async () => null),
  signInWithPasskey: vi.fn(),
  registerThisDevice: vi.fn(),
}));

// jsdom is http, where the real shouldOffer says no, so the screens' tests say yes here and shouldOffer's own rules
// are tested below against a window made for it.
vi.mock('./PasskeyOffer', async (orig) => ({
  ...(await orig<typeof import('./PasskeyOffer')>()),
  shouldOffer: vi.fn(async () => true),
}));

import Login from '../screens/Login';
import { OFFER_KEY } from './PasskeyOffer';
import { registerThisDevice } from './passkeys';

const { shouldOffer } = await vi.importActual<typeof import('./PasskeyOffer')>('./PasskeyOffer');

const USER = { id: 1, username: 'alex', display_name: 'Alex', email: null };
const PASSWORD = 'a-long-password-1';

/** A window the offer can ask: https or not, with or without a platform authenticator, with storage that may throw. */
function fakeWindow(o: { protocol?: string; platform?: boolean; stored?: string | null; storageThrows?: boolean } = {}) {
  const { protocol = 'https:', platform = true, stored = null, storageThrows = false } = o;
  return {
    location: { protocol },
    PublicKeyCredential: { isUserVerifyingPlatformAuthenticatorAvailable: async () => platform },
    localStorage: { getItem: () => { if (storageThrows) throw new Error('blocked'); return stored; } },
  } as unknown as Window;
}

function at(here: boolean) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  qc.setQueryData<Here>(['passkeys-here'], { here, address: 'https://steward.tail1234.ts.net' });
  return qc;
}
const page = () => wrap(<Routes><Route path="/login" element={<Login />} /><Route path="/" element={<p>Home</p>} /></Routes>, '/login', at(true));
function signInWithPassword() {
  stubFetch({ 'POST /api/auth/login': () => reply({ user: USER }) });
  page();
  fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'alex' } });
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: PASSWORD } });
  fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
}

describe('the passkey offer after a password sign-in', () => {
  let setItem: ReturnType<typeof vi.fn>;
  beforeEach(() => {
    vi.mocked(registerThisDevice).mockReset();
    setItem = vi.fn();
    vi.stubGlobal('localStorage', { getItem: () => null, setItem });
  });
  afterEach(() => vi.unstubAllGlobals());

  it('offers a passkey after a password sign-in where passkeys work', async () => {
    signInWithPassword();
    expect(await screen.findByRole('heading', { name: /Sign in faster on this/ })).toBeInTheDocument();
    expect(screen.getByText('Add a passkey. Your password still works too.')).toBeInTheDocument();
    expect(screen.queryByText('Home')).not.toBeInTheDocument();
  });

  it('adds the passkey with the password just typed, then goes on, and keeps no copy of the password', async () => {
    vi.mocked(registerThisDevice).mockResolvedValue({ id: 1 } as never);
    signInWithPassword();
    fireEvent.click(await screen.findByRole('button', { name: 'Add a passkey' }));
    expect(await screen.findByText('Home')).toBeInTheDocument();
    expect(registerThisDevice).toHaveBeenCalledWith(expect.any(String), PASSWORD);
    expect(JSON.stringify(setItem.mock.calls)).not.toContain(PASSWORD);
  });

  it('Not now goes on and is not asked again on this device', async () => {
    signInWithPassword();
    fireEvent.click(await screen.findByRole('button', { name: 'Not now' }));
    expect(await screen.findByText('Home')).toBeInTheDocument();
    expect(setItem).toHaveBeenCalledWith(OFFER_KEY, 'declined');
    expect(registerThisDevice).not.toHaveBeenCalled();
    expect(await shouldOffer(true, fakeWindow({ stored: 'declined' }))).toBe(false);
  });

  it('a passkey this device already has says so and goes on', async () => {
    vi.mocked(registerThisDevice).mockRejectedValue(new ApiError(0, 'This device already has a Steward passkey for you. Sign in with it.'));
    signInWithPassword();
    fireEvent.click(await screen.findByRole('button', { name: 'Add a passkey' }));
    expect(await screen.findByText('Home')).toBeInTheDocument();
  });

  it('shows a registration error under the button and keeps Not now', async () => {
    vi.mocked(registerThisDevice).mockRejectedValue(new ApiError(0, 'The passkey prompt was closed or timed out. Try again.'));
    signInWithPassword();
    fireEvent.click(await screen.findByRole('button', { name: 'Add a passkey' }));
    expect(await screen.findByText('The passkey prompt was closed or timed out. Try again.')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Not now' })).toBeEnabled());
  });

  it('still lets the person say Not now when storage throws', async () => {
    vi.stubGlobal('localStorage', { getItem: () => { throw new Error('blocked'); }, setItem: () => { throw new Error('blocked'); } });
    signInWithPassword();
    fireEvent.click(await screen.findByRole('button', { name: 'Not now' }));
    expect(await screen.findByText('Home')).toBeInTheDocument();
  });
});

describe('shouldOffer', () => {
  it('offers where passkeys bind, over https, with a platform authenticator', async () => {
    expect(await shouldOffer(true, fakeWindow())).toBe(true);
  });

  it('never offers over http, where passkeys cannot bind, or without a platform authenticator', async () => {
    expect(await shouldOffer(true, fakeWindow({ protocol: 'http:' }))).toBe(false);
    expect(await shouldOffer(false, fakeWindow())).toBe(false);
    expect(await shouldOffer(true, fakeWindow({ platform: false }))).toBe(false);
  });

  it('counts storage that throws as not declined', async () => {
    expect(await shouldOffer(true, fakeWindow({ storageThrows: true }))).toBe(true);
  });
});

import AxeBuilder from '@axe-core/playwright';
import { chromium, devices, expect, test as base, type Browser, type BrowserContext, type Page } from '@playwright/test';
import { restoreVault, youMenu } from './fixtures';
import { THEMES } from './open-screen';
import { PHONE_PORT, PHONE_TLS_PORT, TAILNET_HOST } from './ports';

// Steward at two addresses (project 5): the household's address is a tailnet name over https, and its owner's PC
// still opens it at localhost. The server runs on PHONE_PORT with that address (STEWARD_E2E_BASE_URL); tailnet_proxy.py
// stands in for `tailscale serve`, so a request at the tailnet name carries the headers Tailscale adds. The PC is this
// test's own page; the phone is a second Chromium that maps the tailnet name to the proxy and trusts its certificate.
// The empty household: alex (a manager, who has seen the welcome), kit and robin. Specs run in order on one server.
const test = base.extend({
  baseURL: async ({}, use) => { await use(`http://localhost:${PHONE_PORT}`); },
});
test.describe.configure({ mode: 'serial' });

const PHONE_AT = `https://${TAILNET_HOST}:${PHONE_TLS_PORT}`;
const ALEX = { username: 'alex', password: 'pw-demo-alex-2026' };
const THE_LINK_IS_GONE = 'This invite link has expired or was already used. Ask for a new one.';
const OPEN_ON_THE_PHONE = 'Open this link on the phone that will use Steward.';

type Fs = { readFileSync(path: string, encoding: 'utf8'): string };
const NODE_FS: string = 'node:fs';   // imported at run time: the e2e tsconfig carries no Node types

let phone: Browser;
test.beforeAll(async () => {
  // The household here is its own, never the demo's; the call only keeps the rule that every spec starts the demo
  // vault from its seed (tests/test_determinism_ratchet.py), as a spec that does not touch it would.
  await restoreVault();
  const fs = (await import(NODE_FS)) as Fs;
  const spki = fs.readFileSync('test-results/tailnet-spki.txt', 'utf8').trim();
  phone = await chromium.launch({
    args: [`--host-resolver-rules=MAP ${TAILNET_HOST} 127.0.0.1`, `--ignore-certificate-errors-spki-list=${spki}`],
  });
});
test.afterAll(async () => { await phone?.close(); });

/** A phone at the tailnet name: a touch screen with a built-in passkey maker, in the app's own theme. */
async function onThePhone(theme?: 'dark' | 'light') {
  const { defaultBrowserType: _ignored, ...iphone } = devices['iPhone 13'];
  const context = await phone.newContext({ ...iphone, baseURL: PHONE_AT, timezoneId: 'America/Los_Angeles' });
  await context.addInitScript((t) => {
    // The first-use tips stay out of the way; the theme is the app's own setting (spec 2.6).
    localStorage.setItem('steward-swipe-demo', 'done');
    if (t) localStorage.setItem('steward-theme', t);
  }, theme);
  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  await cdp.send('WebAuthn.enable');
  const { authenticatorId } = await cdp.send('WebAuthn.addVirtualAuthenticator', {
    options: { protocol: 'ctap2', transport: 'internal', hasResidentKey: true, hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true },
  });
  const held = async () => (await cdp.send('WebAuthn.getCredentials', { authenticatorId })).credentials;
  return { context, page, held };
}

/** As a browser without passkey autofill: the virtual authenticator answers a waiting autofill request at once, so a
 *  test of the button turns autofill off first (auth.spec.ts). */
async function withoutAutofill(page: Page) {
  await page.addInitScript(() => {
    Object.defineProperty(PublicKeyCredential, 'isConditionalMediationAvailable', { value: async () => false });
  });
}

async function passwordSignIn(page: Page, who: { username: string; password: string }) {
  await page.getByLabel('Username').fill(who.username);
  await page.getByLabel('Password').fill(who.password);
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
}

/** A GET from inside the phone's page: the test's own request client does not use the browser's name mapping. */
const getFromPage = (page: Page, path: string) => page.evaluate(async (p) => {
  const r = await fetch(p);
  return { status: r.status, body: r.ok ? ((await r.json()) as unknown) : null };
}, path);

const cookieNames = async (context: BrowserContext) => (await context.cookies()).map((c) => c.name).sort();

/** The PC (this test's page, at localhost) signs in as alex. */
async function pcAsAlex(page: Page) {
  await page.goto('/login');
  await passwordSignIn(page, ALEX);
  await expect(page).not.toHaveURL(/\/login/);
}

/** A link made on the PC through the API (the invite sheet is the third test's), as `link`, token after the #. */
async function linkFor(page: Page, name: string): Promise<string> {
  const r = await page.request.post('/api/books/ours/join-links', { data: { name, role: 'viewer' } });
  expect(r.status()).toBe(201);
  return ((await r.json()) as { link: string }).link;
}

test("the PC signs in at localhost while Steward's address is the tailnet name", async ({ page, context }) => {
  const here = page.waitForResponse((r) => r.url().endsWith('/api/auth/passkeys/here'));
  await page.goto('/login');
  await expect(page.getByLabel('Username')).toBeVisible();
  expect(await (await here).json()).toEqual({ here: false, address: PHONE_AT });
  await expect(page.getByRole('button', { name: 'Sign in with a passkey' })).toHaveCount(0);
  await passwordSignIn(page, ALEX);
  await expect(page).not.toHaveURL(/\/login/);
  await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible();
  expect(await cookieNames(context)).toEqual(['steward_device', 'steward_session']);
  // The settings page says where passkeys are added instead of offering one here.
  await page.goto('/settings/people');
  await expect(page.getByText(`Add passkeys at ${PHONE_AT}, on the device that will use them.`)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Add this device' })).toHaveCount(0);
});

test('the phone signs in at the tailnet name, is offered a passkey once, and signs in with it next time', async () => {
  const { context, page, held } = await onThePhone();
  try {
    await withoutAutofill(page);
    await page.goto('/login');
    await passwordSignIn(page, ALEX);
    await expect(page.getByRole('heading', { name: 'Sign in faster on this phone' })).toBeVisible();
    await page.getByRole('button', { name: 'Add a passkey' }).click();
    await expect(page.getByRole('heading', { name: 'Sign in faster on this phone' })).toHaveCount(0);
    await expect(page).not.toHaveURL(/\/login/);
    expect(await held()).toHaveLength(1);
    expect(await cookieNames(context)).toEqual(['__Host-steward_device', '__Host-steward_session']);

    await youMenu(page);
    await page.getByRole('button', { name: 'Sign out' }).click();
    await page.getByRole('dialog', { name: 'Sign out of this device?' }).getByRole('button', { name: 'Sign out' }).click();
    await expect(page).toHaveURL(/\/login$/);
    expect((await getFromPage(page, '/api/auth/me')).status).toBe(401);

    await page.getByRole('button', { name: 'Sign in with a passkey' }).click();
    await expect(page).not.toHaveURL(/\/login/);
    await expect(page.getByRole('heading', { name: 'Sign in faster on this phone' })).toHaveCount(0);
    expect((await getFromPage(page, '/api/auth/me')).status).toBe(200);
    expect(await cookieNames(context)).toEqual(['__Host-steward_device', '__Host-steward_session']);
  } finally {
    await context.close();
  }
});

test('an invite made on the PC is joined on the phone with a passkey and no password, once', async ({ page }) => {
  await pcAsAlex(page);
  await page.goto('/b/ours/settings/members');
  await page.getByRole('button', { name: 'Invite with a link' }).click();
  await page.getByRole('dialog', { name: 'First, share Steward in Tailscale' }).getByRole('button', { name: 'Next' }).click();
  const sheet = page.getByRole('dialog', { name: 'Invite with a link' });
  await sheet.getByLabel('Their name').fill('Kit');
  await expect(sheet.getByLabel('Role')).toHaveValue('viewer');
  await sheet.getByRole('button', { name: 'Make the link' }).click();
  const made = page.getByRole('dialog', { name: 'Invite Kit' });
  const link = await made.getByRole('textbox', { name: 'Invite link' }).inputValue();
  expect(link.startsWith(`${PHONE_AT}/join#`)).toBe(true);
  await expect(made.getByText(/^Works once, until /)).toBeVisible();

  const { context, page: there, held } = await onThePhone();
  try {
    await there.goto(link);
    await expect(there.getByRole('heading', { name: 'Alex invited you to Steward' })).toBeVisible();
    await expect(there.getByLabel('Your name')).toHaveValue('Kit');
    await expect(there).toHaveURL(`${PHONE_AT}/join`);   // the token left the address bar
    await there.getByRole('button', { name: 'Add a passkey and join' }).click();
    await expect(there).toHaveURL(/\/b\/ours\//);
    expect(await held()).toHaveLength(1);
    expect(await cookieNames(context)).toEqual(['__Host-steward_device', '__Host-steward_session']);
    const me = (await getFromPage(there, '/api/auth/me')).body as { user: { display_name: string; password?: boolean } };
    expect(me.user.display_name).toBe('Kit');
    expect(me.user.password).toBe(false);
  } finally {
    await context.close();
  }

  // The same link, opened again on another phone: gone.
  const again = await onThePhone();
  try {
    await again.page.goto(link);
    await expect(again.page.getByText(THE_LINK_IS_GONE)).toBeVisible();
  } finally {
    await again.context.close();
  }
});

test('the invite link opened at localhost says to open it on the phone', async ({ page }) => {
  await pcAsAlex(page);
  const link = await linkFor(page, 'Robin');
  await page.context().clearCookies();
  await page.goto(`/join${link.slice(link.indexOf('#'))}`);
  await expect(page.getByText(OPEN_ON_THE_PHONE)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Add a passkey and join' })).toHaveCount(0);
});

for (const [theme, phase] of THEMES) {
  test(`the join page and the offer have no axe violations, ${theme}`, async ({ page }) => {
    await pcAsAlex(page);
    const link = await linkFor(page, 'Pat');
    const tags = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];
    const there = await onThePhone(theme);
    try {
      await there.page.goto(link);
      await expect(there.page.getByRole('button', { name: 'Add a passkey and join' })).toBeVisible();
      await expect(there.page.locator('html')).toHaveAttribute('data-phase', phase);
      await there.page.evaluate(async () => { await document.fonts.ready; });
      expect((await new AxeBuilder({ page: there.page }).withTags(tags).analyze()).violations).toEqual([]);
    } finally {
      await there.context.close();
    }
    const offered = await onThePhone(theme);
    try {
      await offered.page.goto('/login');
      await passwordSignIn(offered.page, { username: 'robin', password: 'pw-demo-robin-2026' });
      await expect(offered.page.getByRole('heading', { name: 'Sign in faster on this phone' })).toBeVisible();
      await expect(offered.page.locator('html')).toHaveAttribute('data-phase', phase);
      await offered.page.evaluate(async () => { await document.fonts.ready; });
      expect((await new AxeBuilder({ page: offered.page }).withTags(tags).analyze()).violations).toEqual([]);
    } finally {
      await offered.context.close();
    }
  });
}

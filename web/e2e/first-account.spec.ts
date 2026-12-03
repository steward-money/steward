import AxeBuilder from '@axe-core/playwright';
import { expect, test as base } from '@playwright/test';
import { freshSetupLink, restoreVault, shown } from './fixtures';
import type { Page } from '@playwright/test';
import { loaded, open, THEMES } from './open-screen';
import { FRESH_KEEPER_PORT, FRESH_PORT } from './ports';

// The first account on a fresh vault (web/e2e/server.sh, STEWARD_E2E_VAULT=fresh): migrated, nobody in it. Each test
// starts from that vault with a link of its own, so none depends on another's account.
const test = base.extend({ baseURL: `http://localhost:${FRESH_PORT}` });
test.describe.configure({ mode: 'serial' });
test.beforeEach(async () => { await restoreVault(FRESH_KEEPER_PORT); });

const TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];
// A password on the list shipped inside Steward (src/steward/data/common-passwords.txt; tests/test_password_rule.py KNOWN).
const LISTED = 'qwerty123456';
const SCREEN = { name: 'setup', route: '/setup', url: '/setup', server: 'demo', signedIn: false, heading: 'Your account' } as const;

test('the account screen: errors on their fields, then an account with no email', async ({ page }) => {
  await page.goto(await freshSetupLink());
  await expect(page.getByRole('heading', { name: 'Your account', level: 1 })).toBeVisible();
  await page.getByLabel('Your name').fill('Casey Rowe');
  await page.getByLabel('Username').fill('casey');
  const password = page.getByLabel('Password', { exact: true });
  await password.fill(LISTED);
  await expect(shown(page, 'That password is on a list of common ones.', { exact: false })).toBeVisible();
  await expect(page.locator('.pace-meter .on')).toHaveCount(0);        // a listed password leaves the meter empty

  await password.fill('a short sentence works well');
  await page.getByLabel('Password again', { exact: true }).fill('a short sentence works wel');
  await page.getByRole('button', { name: 'Create my account' }).click();
  await expect(shown(page, "These don't match yet.")).toBeVisible();
  await expect(page).toHaveURL(/\/setup$/);

  await page.getByLabel('Password again', { exact: true }).fill('a short sentence works well');
  await page.getByRole('button', { name: 'Create my account' }).click();
  await expect(page).not.toHaveURL(/\/setup/);
  const me = (await (await page.request.get('/api/auth/me')).json()) as { user: { username: string; email: string | null } };
  expect(me.user.username).toBe('casey');
  expect(me.user.email ?? '').toBe('');
});

test('Your account has no axe violations, dark and light, empty and with errors', async ({ page }) => {
  const link = await freshSetupLink();
  const found: { theme: string; state: string; id: string; nodes: string[] }[] = [];
  for (const [theme, phase] of THEMES) {
    await page.goto('/api/health');   // an origin to write the theme setting on, and a full load for the link's fragment
    await open(page, link, theme, phase);
    await expect(page.getByLabel('Your name')).toBeVisible();
    await loaded(page, SCREEN);
    for (const state of ['empty', 'with errors']) {
      if (state === 'with errors') {
        await page.getByLabel('Password', { exact: true }).fill(LISTED);
        await page.getByLabel('Password again', { exact: true }).fill('different');
        await page.getByRole('button', { name: 'Create my account' }).click();
        await expect(shown(page, "These don't match yet.")).toBeVisible();
        await expect(shown(page, 'That password is on a list of common ones.', { exact: false })).toBeVisible();
      }
      const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
      found.push(...violations.map((v) => ({ theme, state, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
    }
  }
  expect(found).toEqual([]);
});

const PASSWORD = 'a short sentence works well';
async function makeAccount(page: Page) {
  await page.goto(await freshSetupLink());
  await page.getByLabel('Your name').fill('Casey Rowe');
  await page.getByLabel('Username').fill('casey');
  await page.getByLabel('Password', { exact: true }).fill(PASSWORD);
  await page.getByLabel('Password again', { exact: true }).fill(PASSWORD);
  await page.getByRole('button', { name: 'Create my account' }).click();
}

test('after the account, Your spare key: Later goes on to Steward is home', async ({ page }) => {
  await makeAccount(page);
  await expect(page.getByRole('heading', { name: 'Your spare key', level: 1 })).toBeVisible();
  await page.getByRole('button', { name: 'Later, in Settings' }).click();
  await expect(page.getByRole('heading', { name: 'Steward is home', level: 1 })).toBeVisible();
  await expect(page).toHaveURL(/step=hello/);
});

test('Your spare key has no axe violations, dark and light, before and after showing', async ({ page }) => {
  await makeAccount(page);
  await expect(page.getByRole('heading', { name: 'Your spare key', level: 1 })).toBeVisible();
  const found: { theme: string; state: string; id: string; nodes: string[] }[] = [];
  for (const [theme, phase] of THEMES) {
    await page.goto('/api/health');   // an origin to write the theme setting on
    await open(page, '/b/ours/welcome?step=key&again=1', theme, phase);
    await expect(page.getByRole('heading', { name: 'Your spare key', level: 1 })).toBeVisible();
    for (const state of ['before', 'after']) {
      if (state === 'after') {
        await page.getByRole('button', { name: 'Save my spare key' }).click();
        await page.getByLabel('Your password').fill(PASSWORD);
        await page.getByRole('button', { name: 'Show my spare key' }).click();
        await expect(page.getByRole('button', { name: 'Done' })).toBeVisible();
      }
      const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
      found.push(...violations.map((v) => ({ theme, state, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
    }
  }
  expect(found).toEqual([]);
});

test('under reduced motion the house is lit as the screen opens', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.goto(await freshSetupLink());
  await expect(page.getByLabel('Your name')).toBeVisible();
  const [fill, lit] = await page.evaluate(() => {
    const probe = document.createElement('i');
    probe.style.color = 'var(--scene-lit)';
    document.body.append(probe);
    const lit = getComputedStyle(probe).color;
    probe.remove();
    return [getComputedStyle(document.querySelector('.scene__window')!).fill, lit];
  });
  expect(fill).toBe(lit);
});

test('Steward is home has no axe violations, dark and light', async ({ page }) => {
  await makeAccount(page);
  await expect(page.getByRole('heading', { name: 'Your spare key', level: 1 })).toBeVisible();
  const found: { theme: string; id: string; nodes: string[] }[] = [];
  for (const [theme, phase] of THEMES) {
    await page.goto('/api/health');   // an origin to write the theme setting on
    await open(page, '/b/ours/welcome?step=hello&again=1', theme, phase);
    await expect(page.getByRole('heading', { name: 'Steward is home', level: 1 })).toBeVisible();
    const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
    found.push(...violations.map((v) => ({ theme, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
  }
  expect(found).toEqual([]);
});

test('Look around first opens the sample household', async ({ page }) => {
  await makeAccount(page);
  await page.getByRole('button', { name: 'Later, in Settings' }).click();
  await expect(page.getByRole('heading', { name: 'Steward is home', level: 1 })).toBeVisible();
  await page.getByRole('button', { name: 'Look around first' }).click();
  await expect(page).toHaveURL(/\/b\/sample/);
});

// Restore from a backup (project 3c). The fresh server has no backup folder, and a restore would restart it, so the
// three restore routes are answered here with page.route: the server is never restarted by a test.
const KEY = 'ab12'.repeat(16);
const RUNS = [
  { stamp: '20261120-030000', made_at: '2026-11-20T03:00:00', files: 3 },
  { stamp: '20261119-030000', made_at: '2026-11-19T03:00:00', files: 3 },
];
const WRONG_KEY = "That key doesn't open this backup. Nothing changed.";
type Restore = 'accept' | 'refuse';

/** Answers /api/setup/restore/look, the POST of the key and the status poll. `status` is what the poll says next. */
async function restoreRoutes(page: Page, how: { post?: Restore; status?: () => { state: string; refused: string | null } } = {}) {
  const status = how.status ?? (() => ({ state: 'waiting', refused: null }));
  await page.route('**/api/setup/restore/look', (r) => r.fulfill({ json: { folder: '/restore-from', runs: RUNS } }));
  await page.route('**/api/setup/restore', (r) => {
    if (r.request().method() === 'GET') return r.fulfill({ json: status() });
    if (how.post === 'refuse') return r.fulfill({ status: 422, json: { error: WRONG_KEY, code: 'wrong_key' } });
    return r.fulfill({ status: 202, json: { restoring: true, stamp: RUNS[0].stamp } });
  });
}
const restoreLink = (page: Page) => page.getByRole('button', { name: 'Restore from a backup' });
const restoreHeading = (page: Page) => page.getByRole('heading', { name: 'Restore from a backup', level: 1 });

test('Restore from a backup sits beside the account form and Back returns to it', async ({ page }) => {
  await restoreRoutes(page);
  await page.goto(await freshSetupLink());
  await expect(page.getByRole('heading', { name: 'Your account', level: 1 })).toBeVisible();
  await restoreLink(page).click();
  await expect(restoreHeading(page)).toBeVisible();
  await expect(page.getByText('Backup from', { exact: false })).toContainText('in /restore-from.');
  await page.getByRole('button', { name: 'Make a new account instead' }).click();
  await expect(page.getByRole('heading', { name: 'Your account', level: 1 })).toBeVisible();
  await expect(page.getByLabel('Your name')).toBeVisible();
});

test('the spare key is in no storage, no address and no later request', async ({ page }) => {
  await restoreRoutes(page, { status: () => ({ state: 'done', refused: null }) });
  const sent: { url: string; body: string; method: string }[] = [];
  page.on('request', (r) => sent.push({ url: r.url(), body: r.postData() ?? '', method: r.method() }));
  await page.goto(await freshSetupLink());
  await restoreLink(page).click();
  await page.getByLabel('Spare key').fill(KEY);
  await page.getByRole('button', { name: 'Restore', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Your books are back' })).toBeVisible();
  const runs = [...new Set(Array.from({ length: KEY.length - 7 }, (_, i) => KEY.slice(i, i + 8)))];
  const holds = (text: string) => runs.some((run) => text.includes(run));
  const kept = await page.evaluate(() => JSON.stringify([
    { ...localStorage }, { ...sessionStorage }, document.cookie, location.href, history.state,
  ]));
  expect(holds(kept)).toBe(false);
  expect(holds(page.url())).toBe(false);
  const posts = sent.filter((r) => r.method === 'POST' && new URL(r.url).pathname === '/api/setup/restore');
  expect(posts).toHaveLength(1);
  expect(JSON.parse(posts[0].body)).toMatchObject({ key: KEY });
  for (const r of sent.filter((r) => r !== posts[0])) expect(holds(r.url + r.body)).toBe(false);
  // The page itself holds no copy of it either: the field was cleared when the request returned.
  expect(holds(await page.locator('body').innerText())).toBe(false);
});

test('a wrong key keeps the form, with its words', async ({ page }) => {
  await restoreRoutes(page, { post: 'refuse' });
  await page.goto(await freshSetupLink());
  await restoreLink(page).click();
  await page.getByLabel('Spare key').fill(KEY);
  await page.getByRole('button', { name: 'Restore', exact: true }).click();
  await expect(page.getByRole('alert')).toHaveText(WRONG_KEY);
  await expect(page.getByLabel('Spare key')).toHaveValue('');
  await expect(page.getByRole('button', { name: 'Restore', exact: true })).toBeEnabled();
  await expect(page.getByLabel('An earlier backup')).toBeVisible();      // another backup may still open with this key
});

test('Restore from a backup, a refusal, restoring and done have no axe violations, dark and light', async ({ page }) => {
  let polled = { state: 'waiting', refused: null as string | null };
  await restoreRoutes(page, { status: () => polled });
  const link = await freshSetupLink();
  const found: { theme: string; state: string; id: string; nodes: string[] }[] = [];
  const scan = async (theme: string, state: string) => {
    const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
    found.push(...violations.map((v) => ({ theme, state, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
  };
  for (const [theme, phase] of THEMES) {
    await page.goto('/api/health');   // an origin to write the theme setting on, and a full load for the link's fragment
    await open(page, `${link.split('#')[0]}?restore=1#${link.split('#')[1]}`, theme, phase);
    await expect(restoreHeading(page)).toBeVisible();
    await expect(page.getByLabel('Spare key')).toBeVisible();
    await scan(theme, 'form');
    // A refusal, by the server's own words (a second answer for the POST).
    await page.unroute('**/api/setup/restore');
    await page.route('**/api/setup/restore', (r) => r.fulfill({ status: 422, json: { error: WRONG_KEY, code: 'wrong_key' } }));
    await page.getByLabel('Spare key').fill(KEY);
    await page.getByRole('button', { name: 'Restore', exact: true }).click();
    await expect(page.getByRole('alert')).toHaveText(WRONG_KEY);
    await scan(theme, 'refusal');
    await page.unroute('**/api/setup/restore');
    polled = { state: 'waiting', refused: null };
    await page.route('**/api/setup/restore', (r) => (r.request().method() === 'GET'
      ? r.fulfill({ json: polled }) : r.fulfill({ status: 202, json: { restoring: true, stamp: RUNS[0].stamp } })));
    await page.getByLabel('Spare key').fill(KEY);
    await page.getByRole('button', { name: 'Restore', exact: true }).click();
    await expect(page.getByText('Restoring your books. Steward restarts once.', { exact: true })).toBeVisible();
    await scan(theme, 'restoring');
    polled = { state: 'done', refused: null };
    await expect(page.getByRole('heading', { name: 'Your books are back' })).toBeVisible({ timeout: 10_000 });
    await scan(theme, 'done');
  }
  expect(found).toEqual([]);
});

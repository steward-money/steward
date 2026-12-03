import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';
import { restoreVault } from './fixtures';
import { open, THEMES } from './open-screen';
import { MANAGER_PORT } from './ports';

// The setup window (project 3a) on its own server: the real manager over fakes for Docker, ghcr.io and cosign
// (manager_server.py). Needs `npm run build:manager` first. Each test sets the world it wants with /_e2e/scenario.

const BASE = `http://localhost:${MANAGER_PORT}`;
const E2E_TOKEN = 'e2e-' + 'x'.repeat(39);       // 43 characters, as in manager_server.py
const TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];

test.use({ baseURL: BASE });

// The manager's world is set by each test (scenario below); the demo vault is not used here, and is put back as every
// spec's beforeAll does (the determinism ratchet asks for it).
test.beforeAll(async () => { await restoreVault(); });

async function scenario(page: Page, name: string) {
  const r = await page.request.post(`${BASE}/_e2e/scenario`, { data: { name }, headers: { Origin: BASE } });
  expect(r.status()).toBe(204);
}

const overview = (page: Page) => page.getByRole('heading', { level: 1, name: "Here's what happens" });
const starting = (page: Page) => page.getByRole('heading', { level: 1, name: 'Starting Steward' });
const stewardRunning = async (page: Page) =>
  ((await (await page.request.get(`${BASE}/api/state`, { headers: { 'X-Steward-Setup-Token': E2E_TOKEN } })).json()) as { running: boolean }).running;

test('the overview, Start, then Starting Steward to Started', async ({ page }) => {
  await scenario(page, 'fresh');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(overview(page)).toBeVisible();
  await expect(page).toHaveURL(`${BASE}/`);       // the code is off the address bar
  const items = page.getByRole('listitem');
  await expect(items).toHaveCount(6);
  await expect(items.first()).toContainText('Download Steward');
  await expect(items.first()).toContainText('190 MB');
  await page.getByRole('button', { name: 'Start' }).click();
  await expect(starting(page)).toBeVisible();
  await expect(page.getByText('Step 1 of 6')).toBeVisible();
  const lines = page.getByRole('list').getByRole('listitem');
  await expect(lines).toHaveText(['Downloaded, 190 MB', "Checked: signed by Steward's release build", 'Started']);
  await expect(page.locator('.scene__window')).toHaveAttribute('data-light', 'warming');
  await expect(page.getByRole('button', { name: 'Stop Steward' })).toBeVisible();
  expect(await stewardRunning(page)).toBe(true);
});

test('a slow start shows Starting up while it waits, and keeps the lines before it', async ({ page }) => {
  await scenario(page, 'slow_start');
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Start' }).click();
  await expect(page.getByText('Starting up')).toBeVisible();
  await expect(page.locator('.scene__window')).toHaveAttribute('data-light', 'dark');
  await expect(page.getByText("Checked: signed by Steward's release build")).toBeVisible();
  await expect(page.getByText('Started', { exact: true })).toBeVisible();
});

test('a failed check says so and starts nothing', async ({ page }) => {
  await scenario(page, 'not_signed');
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Start' }).click();
  await expect(page.getByText("The download didn't match Steward's release signature, so it was removed and nothing was started.")).toBeVisible();
  await expect(page.getByRole('button', { name: 'Try again' })).toBeVisible();
  await expect(page.getByText('Started', { exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Stop Steward' })).toHaveCount(0);
  expect(await stewardRunning(page)).toBe(false);
});

test('an earlier install opens the refusal and offers no Start', async ({ page }) => {
  await scenario(page, 'refused');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(page.getByRole('heading', { level: 1, name: 'Steward is already on this computer' })).toBeVisible();
  await expect(page.getByRole('button')).toHaveCount(0);
});

test('under reduced motion each line and the house show their finished state', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await scenario(page, 'fresh');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(overview(page)).toBeVisible();
  expect(await page.evaluate(() => document.getAnimations().length)).toBe(0);
  const fill = page.locator('.manager-tl__fill');
  const track = page.locator('.manager-tl__list');
  const [fillH, trackH] = [(await fill.boundingBox())!.height, (await track.boundingBox())!.height];
  expect(fillH).toBeGreaterThan(trackH - 40);       // the line is full, not drawing
  await page.getByRole('button', { name: 'Start' }).click();
  await expect(page.getByText('Started', { exact: true })).toBeVisible();
  const marks = page.locator('.drawn-check__path');
  await expect(marks).toHaveCount(3);
  for (const m of await marks.all()) await expect(m).toHaveCSS('stroke-dashoffset', '0px');
  await expect(page.locator('.manager-lines .manager-dots')).toBeHidden();      // This computer's own running line keeps its dots
  const lit = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--scene-lit').trim());
  expect(lit).not.toBe('');
  const window = page.locator('.scene__window');
  await expect(window).toHaveAttribute('data-light', 'warming');
  expect(await window.evaluate((e) => getComputedStyle(e).fill)).toBe(await page.evaluate((c) => {
    const probe = document.createElement('i');
    probe.style.color = c;
    document.body.append(probe);
    const rgb = getComputedStyle(probe).color;
    probe.remove();
    return rgb;
  }, lit));
  expect(await page.evaluate(() => document.getAnimations().length)).toBe(0);
});

test('the overview and Starting Steward have no axe violations, dark and light', async ({ page }) => {
  const found: { theme: string; screen: string; id: string; nodes: string[] }[] = [];
  const scan = async (theme: string, screen: string) => {
    const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
    found.push(...violations.map((v) => ({ theme, screen, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
  };
  for (const [theme, phase] of THEMES) {
    await scenario(page, 'fresh');
    await page.goto(`${BASE}/assets/none`);          // an origin to write the theme setting on, and a reload after it
    await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
    await expect(overview(page)).toBeVisible();
    await scan(theme, 'overview');
    await page.getByRole('button', { name: 'Start' }).click();
    await expect(page.getByText('Started', { exact: true })).toBeVisible();
    await scan(theme, 'starting');
  }
  expect(found).toEqual([]);
});

const computer = (page: Page) => page.getByRole('heading', { level: 1, name: 'This computer' });
const LINK_URL = `http://localhost:8420/setup?from=manager#Kq7${'t'.repeat(40)}`;

// Stands in for the browser opening a tab, and records what it was asked to open.
async function recordOpens(page: Page) {
  await page.addInitScript(() => {
    const w = window as unknown as { opened: unknown[] };
    w.opened = [];
    window.open = ((...args: unknown[]) => { w.opened.push(args); return null; }) as typeof window.open;
  });
}
const opened = (page: Page) => page.evaluate(() => (window as unknown as { opened: unknown[] }).opened);

test('Started moves on to This computer: rows, facts, the laptop question, then Continue opens the account page', async ({ page }) => {
  await recordOpens(page);
  await scenario(page, 'fresh');
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Start' }).click();
  await expect(computer(page)).toBeVisible();
  await expect(page.getByText('Step 2 of 6')).toBeVisible();
  await expect(page.getByText(/Docker has .* of memory and \d+ processors?\./)).toBeVisible();
  const group = page.getByRole('group', { name: 'Is this a laptop?' });
  await expect(group).toBeVisible();
  await group.getByRole('button', { name: 'No' }).click();
  await expect(group).toHaveCount(0);
  await expect(page.getByText('A desktop can keep Steward running all day.')).toBeVisible();
  await page.getByRole('button', { name: 'Continue' }).click();
  // The account page is open in another tab; this window moves on to phone access, and keeps the link in case nothing opened.
  await expect(phoneScreen(page)).toBeVisible();
  await expect(page.getByText('Step 5 of 6 · Optional')).toBeVisible();
  await expect(page.getByText('Make your account in your browser first, then come back here.')).toBeVisible();
  expect(await opened(page)).toEqual([[LINK_URL, '_blank', 'noopener']]);
  await expect(page.getByRole('link', { name: 'If nothing opened, open your account page.' })).toHaveAttribute('href', LINK_URL);
  await page.getByRole('button', { name: 'Not now' }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Steward' })).toBeVisible();
});

test('a later paste opens on Steward, not a second install', async ({ page }) => {
  await scenario(page, 'own');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(page.getByRole('heading', { level: 1, name: 'Steward', exact: true })).toBeVisible();
  await expect(page.getByText('Steward is running.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Start', exact: true })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Open Steward' })).toHaveAttribute('href', 'http://localhost:8420');
  await page.getByRole('button', { name: 'Check this computer' }).click();
  await expect(computer(page)).toBeVisible();
});

test('Start again on Steward needs no network: it starts what was downloaded and checked before', async ({ page }) => {
  await scenario(page, 'own_offline');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(page.getByText('Steward is running.')).toBeVisible();
  await page.getByRole('button', { name: 'Stop Steward' }).click();
  await expect(page.getByText('Steward is stopped.')).toBeVisible();
  await page.getByRole('button', { name: 'Start again' }).click();
  await expect(starting(page)).toBeVisible();
  await expect(page.getByRole('list').getByRole('listitem')).toHaveText(['Downloaded', "Checked: signed by Steward's release build", 'Started']);
  expect(await stewardRunning(page)).toBe(true);
});

test('a window from another release names both, and Stop then Start again starts the release installed', async ({ page }) => {
  await scenario(page, 'own_other_release');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(page.getByText('Steward 0.2.0 is installed. This window is from 0.2.1.')).toBeVisible();
  await page.getByRole('button', { name: 'Stop Steward' }).click();
  await expect(page.getByText('Steward is stopped.')).toBeVisible();
  expect(await stewardRunning(page)).toBe(false);
  await page.getByRole('button', { name: 'Start again' }).click();
  await expect(starting(page)).toBeVisible();
  await expect(page.getByRole('list').getByRole('listitem')).toHaveText(['Downloaded', "Checked: signed by Steward's release build", 'Started']);
  expect(await stewardRunning(page)).toBe(true);
});

test('an earlier install is refused, with what was found', async ({ page }) => {
  await scenario(page, 'refused');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(page.getByRole('heading', { level: 1, name: 'Steward is already on this computer' })).toBeVisible();
  await expect(page.getByRole('listitem').first()).not.toBeEmpty();
  await expect(page.getByRole('button')).toHaveCount(0);
});

test('This computer, Steward, the refusal and the no-code page have no axe violations, dark and light', async ({ page }) => {
  const found: { theme: string; screen: string; id: string; nodes: string[] }[] = [];
  const scan = async (theme: string, screen: string) => {
    const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
    found.push(...violations.map((v) => ({ theme, screen, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
  };
  for (const [theme, phase] of THEMES) {
    await scenario(page, 'fresh');
    await page.goto(`${BASE}/assets/none`);
    await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
    await page.getByRole('button', { name: 'Start' }).click();
    await expect(computer(page)).toBeVisible();
    await expect(page.getByRole('group', { name: 'Is this a laptop?' })).toBeVisible();
    await scan(theme, 'this-computer');
    await scenario(page, 'own');
    await page.goto(`${BASE}/assets/none`);
    await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
    await expect(page.getByText('Steward is running.')).toBeVisible();
    await scan(theme, 'steward');
    await scenario(page, 'refused');
    await page.goto(`${BASE}/assets/none`);
    await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
    await expect(page.getByRole('heading', { level: 1, name: 'Steward is already on this computer' })).toBeVisible();
    await scan(theme, 'refused');
    await page.evaluate(() => sessionStorage.clear());      // the tab kept the code
    await open(page, `${BASE}/`, theme, phase);
    await expect(page.getByRole('heading', { level: 1, name: "Open Steward's setup window" })).toBeVisible();
    await scan(theme, 'no-code');
  }
  expect(found).toEqual([]);
});

const updating = (page: Page) => page.getByRole('heading', { level: 1, name: 'Updating Steward' });

test('an update runs from the notice to Started, and the next line is offered', async ({ page }) => {
  await scenario(page, 'own_with_update');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(page.getByText('Steward 0.3.0 is out.')).toBeVisible();
  await expect(page.getByRole('link', { name: "What's new" })).toHaveAttribute('href', /releases\/tag\/v0\.3\.0$/);
  await expect(page.getByRole('switch', { name: 'Check for new versions' })).toBeChecked();
  await page.getByRole('button', { name: 'Update' }).click();
  await expect(updating(page)).toBeVisible();
  await expect(page.getByText('Next time, start setup with this line:')).toBeVisible();
  const lines = page.getByRole('list').getByRole('listitem');
  await expect(lines).toHaveText([/^Checked: signed by/, /^Downloaded/, 'Backed up your books', 'Moving your books to the new version', 'Started Steward 0.3.0']);
  await expect(page.locator('pre code')).toContainText('0.3.0');
  await expect(page.getByRole('button', { name: 'Copy the line' })).toBeVisible();
  await page.getByRole('button', { name: 'Back to Steward' }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Steward', exact: true })).toBeVisible();
  await expect(page.getByText('Steward 0.3.0 is out.')).toHaveCount(0);
});

test('a failed update says it is back on the old version', async ({ page }) => {
  await scenario(page, 'update_fails');
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Update' }).click();
  await expect(page.getByRole('alert')).toHaveText("The update didn't work, so Steward is back on 0.2.0 with your books as they were.");
  await expect(page.getByRole('button', { name: 'Try again' })).toHaveCount(0);
  await expect(page.getByText('Started Steward 0.3.0')).toHaveCount(0);
  await page.getByRole('button', { name: 'Back to Steward' }).click();
  await expect(page.getByText('Steward 0.3.0 is out.')).toBeVisible();
});

test('an adopted 0.1.2 install gets the notice with its hand steps and no other buttons', async ({ page }) => {
  await scenario(page, 'adopted_old');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(page.getByText('Steward 0.3.0 is out.')).toBeVisible();
  await expect(page.getByRole('link', { name: 'How to update this install' })).toHaveAttribute('href', /docs\/guides\/upgrade\.md$/);
  await expect(page.getByRole('button', { name: 'Update', exact: true })).toHaveCount(0);
  for (const name of ['Backups', 'Reset a password', 'Stop Steward', 'Start again']) await expect(page.getByRole('button', { name })).toHaveCount(0);
  await expect(page.getByText("This install's version doesn't have these buttons yet. Updating it brings them.")).toBeVisible();
});

test('Steward, its notice and Updating have no axe violations, dark and light', async ({ page }) => {
  const found: { theme: string; screen: string; id: string; nodes: string[] }[] = [];
  const scan = async (theme: string, screen: string) => {
    const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
    found.push(...violations.map((v) => ({ theme, screen, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
  };
  for (const [theme, phase] of THEMES) {
    await scenario(page, 'own_with_update');
    await page.goto(`${BASE}/assets/none`);
    await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
    await expect(page.getByText('Steward 0.3.0 is out.')).toBeVisible();
    await scan(theme, 'notice');
    await page.getByRole('button', { name: 'Update' }).click();
    await expect(page.getByText('Next time, start setup with this line:')).toBeVisible();
    await scan(theme, 'updating');
    await scenario(page, 'update_fails');
    await page.goto(`${BASE}/assets/none`);
    await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
    await page.getByRole('button', { name: 'Update' }).click();
    await expect(page.getByRole('alert')).toBeVisible();
    await scan(theme, 'rolled-back');
  }
  expect(found).toEqual([]);
});

const backupsPage = (page: Page) => page.getByRole('heading', { level: 1, name: 'Backups' });

test("choose a folder, restore last night's copy, then undo it", async ({ page }) => {
  await scenario(page, 'backups');
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Backups', exact: true }).click();
  await expect(backupsPage(page)).toBeVisible();
  await expect(page.getByText('Copies are kept inside Docker for now.')).toBeVisible();
  await page.getByRole('button', { name: 'Change' }).click();
  await expect(page.getByRole('textbox', { name: 'Folder' })).toHaveValue('C:\\Users\\alex\\Documents\\Steward backups');
  await expect(page.getByText('Steward restarts for a moment.')).toBeVisible();
  await page.getByRole('button', { name: 'Use this folder' }).click();
  await expect(page.getByText('Copies go to C:\\Users\\alex\\Documents\\Steward backups.')).toBeVisible();
  await expect(page.getByText('This folder is on this computer. Keep a copy somewhere else too.')).toBeVisible();
  await expect(page.getByText('Copies already in the old folder stay there.')).toBeVisible();
  await page.getByRole('button', { name: "Restore last night's copy" }).click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText(/puts back your books from last night\. Your books as they are now are kept/)).toBeVisible();
  await sheet.getByRole('button', { name: 'Restore', exact: true }).click();
  // The line is shown in the page and said through the window's polite region, which is outside <main>.
  const main = page.getByRole('main');
  await expect(main.getByText('Put back your books from last night.')).toBeVisible();
  await expect(page.getByTestId('live-said')).toHaveText('Put back your books from last night. Undo');
  await page.getByRole('button', { name: 'Undo' }).click();
  await expect(main.getByText('Put back your books from just before the restore.')).toBeVisible();
  await expect(main.getByText('Putting back your books')).toHaveCount(0);
  expect(await stewardRunning(page)).toBe(true);
});

test('a copy Steward refuses is said plainly, and nothing changes', async ({ page }) => {
  await scenario(page, 'restore_refused');
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Backups', exact: true }).click();
  await page.getByRole('button', { name: "Restore last night's copy" }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Restore', exact: true }).click();
  await expect(page.getByRole('alert')).toHaveText("These copies don't open with this install's key, so nothing changed.");
  expect(await stewardRunning(page)).toBe(true);
});

test('Backups and its confirm have no axe violations, dark and light', async ({ page }) => {
  const found: { theme: string; screen: string; id: string; nodes: string[] }[] = [];
  const scan = async (theme: string, screen: string) => {
    const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
    found.push(...violations.map((v) => ({ theme, screen, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
  };
  for (const [theme, phase] of THEMES) {
    await scenario(page, 'backups');
    await page.goto(`${BASE}/assets/none`);
    await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
    await page.getByRole('button', { name: 'Backups', exact: true }).click();
    await expect(page.getByRole('button', { name: "Restore last night's copy" })).toBeVisible();
    await scan(theme, 'backups');
    await page.getByRole('button', { name: 'Change' }).click();
    await scan(theme, 'folder');
    await page.getByRole('button', { name: 'Cancel' }).click();
    await page.getByRole('button', { name: "Restore last night's copy" }).click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await scan(theme, 'confirm');
  }
  expect(found).toEqual([]);
});

test('an earlier install is managed here, then let go with Undo', async ({ page }) => {
  await scenario(page, 'adoptable');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(page.getByRole('heading', { level: 1, name: 'Steward is already on this computer' })).toBeVisible();
  await expect(page.getByText('You can manage it from here as it is. Its folder, its key and its settings stay the same.')).toBeVisible();
  await expect(page.getByText('Its books are in /home/alex/steward/deploy/data.')).toBeVisible();
  await page.getByRole('button', { name: 'Leave it alone' }).click();
  await expect(page.getByText('Open it as you did before, at http://localhost:8420.')).toBeVisible();
  await expect(page.getByRole('button')).toHaveCount(0);
  await page.reload();
  await page.getByRole('button', { name: 'Manage it here' }).click();
  await expect(page.getByText('Managed here as it is.')).toBeVisible();
  for (const name of ['Stop Steward', 'Start again']) await expect(page.getByRole('button', { name })).toHaveCount(0);
  await page.getByRole('button', { name: 'Stop managing it here' }).click();
  await expect(page.getByText('This window no longer manages it. Nothing about it changed.')).toBeVisible();
  await page.getByRole('button', { name: 'Undo' }).click();
  await expect(page.getByText('Managed here as it is.')).toBeVisible();
});

test('two earlier installs are not chosen between', async ({ page }) => {
  await scenario(page, 'adopt_several');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(page.getByText("Steward found more than one install, so it won't choose between them.")).toBeVisible();
  await expect(page.getByRole('button')).toHaveCount(0);
});

test('a password is reset for kit', async ({ page }) => {
  await scenario(page, 'reset');
  const bodies: string[] = [];
  page.on('request', (r) => { if (r.url().endsWith('/api/reset-password')) bodies.push(r.postData() ?? ''); });
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Reset a password' }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Reset a password' })).toBeVisible();
  await page.getByLabel('Whose password').selectOption('kit');
  const secret = 'a long and unusual phrase 42';
  await page.getByLabel('New password', { exact: true }).fill(secret);
  await page.getByLabel('New password again').fill(secret);
  await expect(page.getByText('This signs them out everywhere and removes their passkeys.')).toBeVisible();
  await page.getByRole('button', { name: 'Reset password' }).click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText("Reset Kit's password? This can't be undone.")).toBeVisible();
  await sheet.getByRole('button', { name: 'Reset password' }).click();
  await expect(page.getByText('Kit can sign in with the new password.')).toBeVisible();
  expect(bodies).toEqual([JSON.stringify({ username: 'kit', password: secret })]);
  expect(await page.locator('body').innerText()).not.toContain(secret);
  await expect(page.getByLabel('New password', { exact: true })).toHaveValue('');
});

test('Refused with its offer and Reset a password have no axe violations, dark and light', async ({ page }) => {
  const found: { theme: string; screen: string; id: string; nodes: string[] }[] = [];
  const scan = async (theme: string, screen: string) => {
    const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
    found.push(...violations.map((v) => ({ theme, screen, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
  };
  for (const [theme, phase] of THEMES) {
    await scenario(page, 'adoptable');
    await page.goto(`${BASE}/assets/none`);
    await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
    await expect(page.getByRole('button', { name: 'Manage it here' })).toBeVisible();
    await scan(theme, 'refused-offer');
    await scenario(page, 'reset');
    await page.goto(`${BASE}/assets/none`);
    await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
    await page.getByRole('button', { name: 'Reset a password' }).click();
    await expect(page.getByLabel('Whose password')).toBeVisible();
    await scan(theme, 'reset');
    await page.getByLabel('New password', { exact: true }).fill('a long and unusual phrase 42');
    await page.getByLabel('New password again').fill('a long and unusual phrase 42');
    await page.getByRole('button', { name: 'Reset password' }).click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await scan(theme, 'reset-confirm');
  }
  expect(found).toEqual([]);
});

// Phone access (project 5): the manager's own install on the fakes, with Tailscale's sidecar scripted by /_e2e/phone.
const TAILNET_LOGIN = 'https://login.tailscale.com/a/1a2b3c4d5e';
const ADDRESS = 'https://steward.tail0e2e.ts.net';
const phoneScreen = (page: Page) => page.getByRole('heading', { level: 1, name: 'Reach it from your phone' });
async function sidecarSays(page: Page, status: 'running' | 'https_on' | 'renamed' | 'numbered' | 'expiring') {
  const r = await page.request.post(`${BASE}/_e2e/phone`, { data: { status }, headers: { Origin: BASE } });
  expect(r.status()).toBe(204);
}
/** Steward's phone row: a button to the screen while it is off, and Show the code once it is on. */
const phoneRow = (page: Page, name: string) =>
  page.getByRole('button', { name: ['phone_on', 'phone_renamed', 'phone_expiry'].includes(name) ? 'Show the code' : 'Reach it from your phone' });
async function openPhone(page: Page, name: string) {
  await scenario(page, name);
  await page.goto(`/#${E2E_TOKEN}`);
  await phoneRow(page, name).click();
  await expect(phoneScreen(page)).toBeVisible();
}

test('phone access: sign in, a missing setting, then the address and its code', async ({ page }) => {
  await openPhone(page, 'phone_signing_in');
  await expect(page.getByText('Steward restarts once to take its new address. This computer keeps opening it at http://localhost:8420.')).toBeVisible();
  await page.getByRole('button', { name: 'Turn on phone access' }).click();
  const signIn = page.getByRole('link', { name: 'Sign in to Tailscale' });
  await expect(signIn).toHaveAttribute('href', TAILNET_LOGIN);
  await expect(signIn).toHaveAttribute('target', '_blank');
  await sidecarSays(page, 'running');
  await expect(page.getByText('Signed in to Tailscale as alex@example.com')).toBeVisible();
  const need = page.getByText("Turn on HTTPS Certificates in Tailscale's admin console.");
  await expect(need).toBeVisible();
  await expect(need.getByRole('link', { name: 'admin console' })).toHaveAttribute('href', 'https://login.tailscale.com/admin/dns');
  await sidecarSays(page, 'https_on');
  await page.getByRole('button', { name: 'Check again' }).click();
  await expect(page.getByText('Steward is on your network')).toBeVisible();
  await expect(page.getByRole('img', { name: "QR code for Steward's address" })).toBeVisible();
  await expect(page.getByText(ADDRESS)).toBeVisible();
  await expect(page.getByText('Starting Tailscale')).toBeVisible();
  const state = (await (await page.request.get(`${BASE}/api/state`, { headers: { 'X-Steward-Setup-Token': E2E_TOKEN } })).json()) as { phone: { on: boolean; address: string } };
  expect(state.phone).toEqual({ on: true, address: ADDRESS });
});

test('turning phone access off says what stays and offers it again', async ({ page }) => {
  await openPhone(page, 'phone_on');
  await expect(page.getByText(ADDRESS)).toBeVisible();
  await page.getByRole('button', { name: 'Turn phone access off' }).click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText("Phones, and anyone you invited, can't reach Steward until it's on again. Steward restarts once.")).toBeVisible();
  await sheet.getByRole('button', { name: 'Keep it on' }).click();
  await expect(sheet).toBeHidden();
  await expect(page.getByText(ADDRESS)).toBeVisible();
  await page.getByRole('button', { name: 'Turn phone access off' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Turn phone access off' }).click();
  await expect(page.getByText(/Phone access is off\. Steward is at http:\/\/localhost:8420 only\./)).toBeVisible();
  await expect(page.getByRole('link', { name: 'admin console' })).toHaveAttribute('href', 'https://login.tailscale.com/admin/machines');
  await sidecarSays(page, 'https_on');
  await page.getByRole('button', { name: 'Turn it on again' }).click();     // no sign-in: Tailscale kept its place
  await expect(page.getByText('Steward is on your network')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Sign in to Tailscale' })).toHaveCount(0);
});

test('phone access waiting on its sign-in can be turned off there, after a reload too', async ({ page }) => {
  await openPhone(page, 'phone_signing_in');
  await page.getByRole('button', { name: 'Turn on phone access' }).click();
  await expect(page.getByRole('link', { name: 'Sign in to Tailscale' })).toBeVisible();
  await page.reload();                               // the window opened again: Installed, then the same screen
  await phoneRow(page, 'phone_signing_in').click();
  await expect(page.getByRole('link', { name: 'Sign in to Tailscale' })).toBeVisible();
  await page.getByRole('button', { name: 'Turn phone access off' }).click();
  await expect(page.getByText('Phone access is off. Steward is at http://localhost:8420 only.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Turn it on again' })).toBeFocused();
  await expect(page.getByRole('link', { name: 'Sign in to Tailscale' })).toHaveCount(0);
});

test('a renamed device is offered, not moved', async ({ page }) => {
  await openPhone(page, 'phone_renamed');
  await expect(page.getByText(/Steward's name on your Tailscale network is now house\.tail0e2e\.ts\.net\. Passkeys made at the old address stop working\./)).toBeVisible();
  await expect(page.getByText(ADDRESS)).toBeVisible();           // still where it was
  await page.getByRole('button', { name: 'Move it' }).click();
  await expect(page.getByText('https://house.tail0e2e.ts.net')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Move it' })).toHaveCount(0);
});

test('the phone screens have no axe violations, dark and light', async ({ page }) => {
  const found: { theme: string; screen: string; id: string; nodes: string[] }[] = [];
  const scan = async (theme: string, screen: string) => {
    const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
    found.push(...violations.map((v) => ({ theme, screen, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
  };
  for (const [theme, phase] of THEMES) {
    const reach = async (name: string) => {
      await scenario(page, name);
      await page.goto(`${BASE}/assets/none`);
      await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
      await phoneRow(page, name).click();
      await expect(phoneScreen(page)).toBeVisible();
    };
    await reach('phone_off');
    await expect(page.getByRole('button', { name: 'Turn on phone access' })).toBeVisible();
    await scan(theme, 'phone-off');
    await reach('phone_signing_in');
    await page.getByRole('button', { name: 'Turn on phone access' }).click();
    await expect(page.getByRole('link', { name: 'Sign in to Tailscale' })).toBeVisible();
    await scan(theme, 'phone-sign-in');
    await reach('phone_https_off');
    await page.getByRole('button', { name: 'Turn on phone access' }).click();
    await expect(page.getByRole('button', { name: 'Check again' })).toBeVisible();
    await scan(theme, 'phone-settings');
    await reach('phone_on');
    await expect(page.getByRole('img', { name: "QR code for Steward's address" })).toBeVisible();
    await scan(theme, 'phone-on');
    await page.getByRole('button', { name: 'Turn phone access off' }).click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await scan(theme, 'phone-off-confirm');
    await reach('phone_renamed');
    await expect(page.getByRole('button', { name: 'Move it' })).toBeVisible();
    await scan(theme, 'phone-renamed');
  }
  expect(found).toEqual([]);
});

test('under reduced motion the path and the lines show their finished state', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await openPhone(page, 'phone_on');
  await expect(page.getByText('Steward is on your network')).toBeVisible();
  const marks = page.locator('.drawn-check__path');
  await expect(marks).toHaveCount(3);
  for (const m of await marks.all()) await expect(m).toHaveCSS('stroke-dashoffset', '0px');
  await expect(page.locator('.manager-lines .manager-dots')).toBeHidden();      // This computer's own running line keeps its dots
  const path = page.locator('.scene__path');
  await expect(path).toHaveCount(1);
  await expect(path).toHaveCSS('stroke-dashoffset', '0px');
  expect(await page.evaluate(() => document.getAnimations().length)).toBe(0);
});

// Ask on the same PC (project 6): the manager's own install on the fakes, with the gateway scripted by /_e2e/ask.
const KEY = 'test-key-' + 'A1b2'.repeat(12);        // the key every test types; no real key is ever used
const ANTHROPIC_KEYS = 'https://console.anthropic.com/settings/keys';
const askScreen = (page: Page) => page.getByRole('heading', { level: 1, name: 'Ask' });
const modelScreen = (page: Page) => page.getByRole('heading', { level: 1, name: 'A local model' });
async function gatewaySays(page: Page, say: string) {
  const r = await page.request.post(`${BASE}/_e2e/ask`, { data: { say }, headers: { Origin: BASE } });
  expect(r.status()).toBe(204);
}
/** Ask's screen from Installed: its row's button while Ask is off or kept, and Open Ask once it is turned on, which
 *  opens on the step that is next with no question about turning it off. */
async function reachAsk(page: Page, name: string) {
  const off = ['ask_off', 'ask_low_memory', 'ask_low_memory_windows', 'ask_kept'].includes(name);
  await page.getByRole('button', { name: off ? (name === 'ask_kept' ? 'Turn it on again' : 'Ask') : 'Open Ask', exact: true }).click();
  await expect(askScreen(page)).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(0);
}
async function openAsk(page: Page, name: string) {
  await scenario(page, name);
  await page.goto(`/#${E2E_TOKEN}`);
  await reachAsk(page, name);
}
async function openModel(page: Page, name: string) {
  await openAsk(page, name);
  await page.getByRole('button', { name: 'A model on this computer' }).click();
  await expect(modelScreen(page)).toBeVisible();
}
const keyField = (page: Page) => page.getByLabel('Claude API key');
async function saveKey(page: Page, key = KEY) {
  await keyField(page).fill(key);
  await page.getByRole('button', { name: 'Save the key' }).click();
}

test('adding Ask: what it takes, the download, the name check, the key, the code, then on', async ({ page }) => {
  await scenario(page, 'ask_off');
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Ask', exact: true }).click();
  await expect(askScreen(page)).toBeVisible();
  await expect(page.getByText("About 2 cents a question at Claude's prices, with a $10 a month cap you can change.")).toBeVisible();
  await expect(page.getByText('Two downloads: the gateway, then its name check, about 1.5 GB.')).toBeVisible();
  await expect(page.getByText('6 GB of memory for Docker.')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Anthropic' })).toHaveAttribute('href', ANTHROPIC_KEYS);
  await expect(page.getByText('Steward restarts once to find its gateway.')).toBeVisible();
  await page.getByRole('button', { name: 'Add Ask' }).click();
  await expect(keyField(page)).toBeVisible();                 // the gateway is up and its name check is ready
  // The size is kept only if a poll lands during the download, which the fake finishes at once; Ask.test.tsx holds the size.
  await expect(page.getByText(/^Downloaded the gateway/)).toBeVisible();
  await expect(page.getByText("Checked: signed by Steward's release build")).toBeVisible();
  await expect(page.getByText('The gateway is running')).toBeVisible();
  await expect(page.getByText('The name check is ready')).toBeVisible();
  await expect(keyField(page)).toHaveAttribute('type', 'text');         // no password field a browser offers to save
  await saveKey(page);
  await expect(page.getByText('The Claude key works')).toBeVisible();
  await page.getByRole('button', { name: 'Show the code' }).click();
  await expect(page.getByText('K7M-4QX')).toBeVisible();
  await gatewaySays(page, 'paired');
  await expect(page.getByText('Ask is on.')).toBeVisible();
  await expect(page.getByText('Paired with Steward')).toBeVisible();
  await expect(page.getByText("In Steward, turn on chat for your book under Settings, then Chat. It shows what Claude will and won't see first.")).toBeVisible();
  const state = (await (await page.request.get(`${BASE}/api/state`, { headers: { 'X-Steward-Setup-Token': E2E_TOKEN } })).json()) as { ask: { on: boolean } };
  expect(state.ask.on).toBe(true);
});

test('Installed says Ask is on, and smokes, only once it is paired; before then Open Ask goes to the step that is next', async ({ page }) => {
  await scenario(page, 'ask_key');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(page.getByText("Ask isn't ready yet.")).toBeVisible();
  await expect(page.getByText('Ask is on.')).toHaveCount(0);
  await expect(page.locator('.scene__puff')).toHaveCount(0);
  await page.getByRole('button', { name: 'Open Ask' }).click();
  await expect(keyField(page)).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await scenario(page, 'ask_on');
  await page.goto(`${BASE}/assets/none`);          // a page that isn't the app, so the next address loads it again
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(page.getByText('Ask is on.')).toBeVisible();
  await expect(page.locator('.scene__puff')).toHaveCount(3);
});

test('the name check is still getting ready, then the key is asked for', async ({ page }) => {
  await openAsk(page, 'ask_name_check');
  await expect(page.getByText('Getting the name check ready. This download happens once.')).toBeVisible();
  await expect(keyField(page)).toHaveCount(0);
  await gatewaySays(page, 'healthy');
  await expect(keyField(page)).toBeVisible();
});

test('too little memory downloads nothing and says how much Ask needs', async ({ page }) => {
  await openAsk(page, 'ask_low_memory');
  await page.getByRole('button', { name: 'Add Ask' }).click();
  await expect(page.getByText('Docker has 4 GB here; Ask needs 6.')).toBeVisible();
  await expect(page.getByText("This computer doesn't have the memory for Ask.")).toBeVisible();      // Linux: nothing to raise, nothing offered
  await expect(page.getByText(/Downloaded the gateway/)).toHaveCount(0);
  await expect(page.getByRole('button', { name: /^(Try again|Add Ask)$/ })).toHaveCount(0);
});

test("the setup window's storage never holds any part of the key once it is saved", async ({ page }) => {
  await openAsk(page, 'ask_key');
  await expect(page.locator('input[type="password"], input[autocomplete*="password"]')).toHaveCount(0);   // nothing a browser offers to save
  await saveKey(page);
  await expect(page.getByRole('button', { name: 'Show the code' })).toBeVisible();
  await expect(keyField(page)).toHaveCount(0);
  // Every piece of eight characters of the key's secret part, in localStorage, sessionStorage, every IndexedDB store
  // and the cookies.
  const kept = await page.evaluate(async () => {
    const stores: unknown[] = [];
    const dbs = 'databases' in indexedDB ? await indexedDB.databases() : [];
    for (const { name } of dbs) {
      if (!name) continue;
      const db = await new Promise<IDBDatabase>((ok, fail) => { const r = indexedDB.open(name); r.onsuccess = () => ok(r.result); r.onerror = () => fail(r.error); });
      for (const store of Array.from(db.objectStoreNames)) {
        stores.push(await new Promise((ok) => { const q = db.transaction(store).objectStore(store).getAll(); q.onsuccess = () => ok(q.result); q.onerror = () => ok(null); }));
      }
      db.close();
    }
    return JSON.stringify([{ ...localStorage }, { ...sessionStorage }, dbs.map((d) => d.name), stores, document.cookie]);
  });
  const secret = KEY.slice('test-key-'.length);
  for (let i = 0; i + 8 <= secret.length; i++) expect(kept).not.toContain(secret.slice(i, i + 8));
});

test('the key is in no storage, no address and no later request once it is saved', async ({ page }) => {
  const sent: { url: string; method: string; body: string | null; headers: string }[] = [];
  page.on('request', (r) => sent.push({ url: r.url(), method: r.method(), body: r.postData(), headers: JSON.stringify(r.headers()) }));
  await openAsk(page, 'ask_key');
  await saveKey(page);
  await expect(page.getByRole('button', { name: 'Show the code' })).toBeVisible();
  await page.getByRole('button', { name: 'Show the code' }).click();
  await expect(page.getByText('K7M-4QX')).toBeVisible();
  const holding = sent.filter((r) => `${r.url}\n${r.body ?? ''}\n${r.headers}`.includes(KEY));
  expect(holding.map((r) => `${r.method} ${new URL(r.url).pathname}`)).toEqual(['POST /api/ask/key']);
  expect(JSON.parse(holding[0]!.body!)).toEqual({ key: KEY });
  expect(page.url()).not.toContain(KEY);
  const kept = await page.evaluate(() => JSON.stringify([{ ...localStorage }, { ...sessionStorage }, document.documentElement.outerHTML, document.cookie]));
  expect(kept).not.toContain(KEY);
});

test('a refused key stays on the key step with its words', async ({ page }) => {
  await openAsk(page, 'ask_key');
  await gatewaySays(page, 'key_refused');
  await saveKey(page);
  await expect(page.getByText("Anthropic refused that key, so it wasn't kept.", { exact: true })).toBeVisible();
  await expect(keyField(page)).toBeVisible();
  await expect(keyField(page)).toHaveValue('');
  await expect(page.getByRole('button', { name: 'Show the code' })).toHaveCount(0);
});

test('the code is read here and typed in Steward: the link to Steward carries no code', async ({ page }) => {
  await openAsk(page, 'ask_pair');
  await page.getByRole('button', { name: 'Show the code' }).click();
  await expect(page.getByText('Type this code in Steward')).toBeVisible();
  // Seen as it is typed, read out a character at a time by the text beside it (no aria-label on the paragraph).
  const code = page.getByText('K7M-4QX', { exact: true });
  await expect(code).toBeVisible();
  await expect(code).toHaveAttribute('aria-hidden', 'true');
  await expect(page.locator('p').filter({ has: code })).toMatchAriaSnapshot('- paragraph: K 7 M, 4 Q X');
  await expect(page.getByText('It works for 10 more minutes.')).toBeVisible();
  await expect(page.getByText('In Steward, open Settings, then Get Steward ready, and type it under Ask.')).toBeVisible();
  const link = page.getByRole('link', { name: 'Open Steward' });
  await expect(link).toHaveAttribute('href', 'http://localhost:8420');
  expect(await link.getAttribute('href')).not.toMatch(/K7M|4QX/);
});

test('a code that stopped working offers a new one', async ({ page }) => {
  await openAsk(page, 'ask_pair');
  await page.getByRole('button', { name: 'Show the code' }).click();
  await expect(page.getByText('K7M-4QX')).toBeVisible();
  await gatewaySays(page, 'code_gone');
  await expect(page.getByText('That code stopped working.')).toBeVisible();
  await expect(page.getByText('K7M-4QX')).toHaveCount(0);
  await page.getByRole('button', { name: 'Get a new code' }).click();
  await expect(page.getByText('K7M-4QX')).toBeVisible();
});

test('turning Ask off says what is kept and offers it again; on again needs no key or code', async ({ page }) => {
  await openAsk(page, 'ask_on');
  await page.getByRole('button', { name: 'Turn Ask off' }).click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText('The gateway stops and Steward restarts once. The Claude key, the pairing and any model stay on this computer, so turning Ask on again needs no key or code. It downloads the gateway again only after an update, or if Docker removed it.')).toBeVisible();
  await sheet.getByRole('button', { name: 'Turn Ask off' }).click();
  await expect(page.getByText('Ask is off. The Claude key, the pairing and any model are kept on this computer.')).toBeVisible();
  await page.getByRole('button', { name: 'Turn it on again' }).click();
  await expect(page.getByText('Ask is on.')).toBeVisible();         // no download, no key, no code
  await expect(keyField(page)).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Show the code' })).toHaveCount(0);
});

test('removing the key asks first and keeps it until it is confirmed', async ({ page }) => {
  await openAsk(page, 'ask_on');
  await page.getByRole('button', { name: 'Remove the Claude key' }).click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText("Ask stops answering until you paste a key again. This can't be undone here. To retire the key itself, delete it at Anthropic.")).toBeVisible();
  await sheet.getByRole('button', { name: 'Remove the Claude key' }).click();
  await expect(page.getByText('The Claude key is removed from this computer.')).toBeVisible();
  await expect(keyField(page)).toBeVisible();
});

test('with a card: Ollama in Docker, a download with its sizes, stopped and started again', async ({ page }) => {
  await openModel(page, 'ask_card');
  await expect(page.getByText('On your graphics card (NVIDIA GeForce RTX 3060), in Docker')).toBeVisible();
  await expect(page.getByText('It runs with no way out to the internet.')).toBeVisible();
  await expect(page.getByText("Ollama's own app")).toHaveCount(0);
  await gatewaySays(page, 'ollama_held');
  await page.getByRole('button', { name: 'Use it' }).click();
  await expect(page.getByText('Downloading Ollama, 0.4 of 1.2 GB')).toBeVisible();       // Ollama's image, while it downloads
  await expect(page.getByRole('progressbar', { name: 'Downloading Ollama' })).toHaveAttribute('value', '400000000');
  await expect(page.getByRole('button', { name: 'Use it' })).toBeDisabled();
  await gatewaySays(page, 'ollama_go');
  await expect(page.getByRole('button', { name: 'Download the model for scanned pages, 7.2 GB' })).toBeVisible();
  await expect(page.getByText(/^Downloading Ollama/)).toHaveCount(0);
  await page.getByRole('button', { name: 'Download the sorting model, 6.6 GB' }).click();
  await expect(page.getByText('Downloading', { exact: true })).toBeVisible();
  await gatewaySays(page, 'pull_45');
  await expect(page.getByRole('progressbar', { name: 'Downloading' })).toHaveAttribute('value', '3000000000');
  await expect(page.getByText('3.0 of 6.6 GB')).toBeVisible();
  await page.getByRole('button', { name: 'Stop the download' }).click();
  await expect(page.getByText('The download stopped. Start it again and it carries on from where it stopped.')).toBeVisible();
  await page.getByRole('button', { name: 'Download the sorting model, 6.6 GB' }).click();
  await expect(page.getByText('Downloading', { exact: true })).toBeVisible();
  await gatewaySays(page, 'pull_done');
  await expect(page.getByText('The sorting model is ready')).toBeVisible();
});

test("without a card on Windows: D13's sentence, Check for Ollama, then its download", async ({ page }) => {
  await openModel(page, 'ask_app');
  await expect(page.getByText("Ollama's own app runs outside Docker, so Steward can't cut off its internet access the way it does for a model in Docker. Your transaction descriptions, statement pages and redacted questions go to it on this computer.")).toBeVisible();
  await expect(page.getByRole('link', { name: 'Ollama' })).toHaveAttribute('href', 'https://ollama.com/download');
  await expect(page.getByRole('button', { name: 'Use it' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: "Use Ollama's app" })).toHaveCount(0);
  await page.getByRole('button', { name: 'Check for Ollama' }).click();
  await expect(page.getByText(/^Ollama isn't answering on this computer\./)).toBeVisible();
  await gatewaySays(page, 'ollama_app');
  await page.getByRole('button', { name: 'Check for Ollama' }).click();
  await expect(page.getByText('Ollama 0.12.3 is answering.')).toBeVisible();
  await page.getByRole('button', { name: "Use Ollama's app" }).click();
  await expect(page.getByRole('button', { name: 'Download the sorting model, 6.6 GB' })).toBeVisible();
  await expect(page.getByText(/^Ollama's own app runs outside Docker/)).toBeVisible();      // kept once chosen
  await expect(page.getByRole('button', { name: 'Download the model for scanned pages, 7.2 GB' })).toBeVisible();      // the app's own hardware is Ollama's to judge
  await page.getByRole('button', { name: 'Download the sorting model, 6.6 GB' }).click();
  await gatewaySays(page, 'pull_45');
  await expect(page.getByText('3.0 of 6.6 GB')).toBeVisible();
});

test('on Linux without a card nothing is offered to download', async ({ page }) => {
  await openModel(page, 'ask_linux');
  await expect(page.getByText('Needs a graphics card. Your rules and Review sort without one.')).toBeVisible();
  await expect(page.getByRole('link', { name: 'by hand' })).toHaveAttribute('href', 'https://github.com/steward-money/steward/blob/main/docs/guides/gpu.md');
  await expect(page.getByRole('button', { name: /^Download|^Use|^Check for Ollama/ })).toHaveCount(0);
});

test('an adopted install gets one line', async ({ page }) => {
  await scenario(page, 'ask_adopted');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(page.getByText("This install's gateway is set in its own files.")).toBeVisible();
  await expect(page.getByRole('link', { name: 'The gateway guide' })).toHaveAttribute('href', 'https://github.com/steward-money/steward/blob/main/docs/guides/gateway.md');
  await expect(page.getByRole('button', { name: /^Ask$|Turn Ask off|Turn it on again/ })).toHaveCount(0);
});

test('the machine check shows Sorting once a model is there, and a plain line when it cannot run', async ({ page }) => {
  await scenario(page, 'ask_card');
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Check this computer' }).click();
  await expect(computer(page)).toBeVisible();
  await expect(page.getByText('Sorting', { exact: true })).toBeVisible();
  await expect(page.getByText(/^50 rows in/)).toHaveCount(0);
  await gatewaySays(page, 'pull_done');
  await page.getByRole('button', { name: 'Check again' }).click();
  await expect(page.getByText('50 rows in 4.1 s')).toBeVisible();
  await scenario(page, 'ask_linux');
  await page.goto(`${BASE}/assets/none`);          // a page that isn't the app, so the next address loads it again
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Check this computer' }).click();
  await expect(page.getByText('Needs a graphics card. Your rules and Review sort without one.')).toBeVisible();
});

test('the Ask screens have no axe violations, phone and laptop, dark and light', async ({ page }) => {
  test.setTimeout(180_000);              // a dozen states in two themes, each reached from its own scenario
  const found: { theme: string; screen: string; id: string; nodes: string[] }[] = [];
  const scan = async (theme: string, screen: string) => {
    const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
    found.push(...violations.map((v) => ({ theme, screen, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
  };
  for (const [theme, phase] of THEMES) {
    const reach = async (name: string, model = false) => {
      await scenario(page, name);
      await page.goto(`${BASE}/assets/none`);
      await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
      if (name === 'ask_adopted') return;
      await reachAsk(page, name);
      if (model) {
        await page.getByRole('button', { name: 'A model on this computer' }).click();
        await expect(modelScreen(page)).toBeVisible();
      }
    };
    await reach('ask_off');
    await expect(page.getByRole('button', { name: 'Add Ask' })).toBeVisible();
    await scan(theme, 'ask-off');
    await reach('ask_low_memory');
    await page.getByRole('button', { name: 'Add Ask' }).click();
    await expect(page.getByText('Docker has 4 GB here; Ask needs 6.')).toBeVisible();
    await scan(theme, 'ask-needs-memory');
    await reach('ask_name_check');
    await expect(page.getByText('Getting the name check ready. This download happens once.')).toBeVisible();
    await scan(theme, 'ask-name-check');
    await reach('ask_key');
    await expect(keyField(page)).toBeVisible();
    await scan(theme, 'ask-key');
    await gatewaySays(page, 'key_refused');
    await saveKey(page);
    await expect(page.getByText("Anthropic refused that key, so it wasn't kept.", { exact: true })).toBeVisible();
    await scan(theme, 'ask-key-refused');
    await reach('ask_pair');
    await page.getByRole('button', { name: 'Show the code' }).click();
    await expect(page.getByText('K7M-4QX')).toBeVisible();
    await scan(theme, 'ask-code');
    await gatewaySays(page, 'code_gone');
    await expect(page.getByText('That code stopped working.')).toBeVisible();
    await scan(theme, 'ask-code-gone');
    await reach('ask_on');
    await expect(page.getByText('Ask is on.')).toBeVisible();
    await scan(theme, 'ask-on');
    await page.getByRole('button', { name: 'Turn Ask off' }).click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await scan(theme, 'ask-off-confirm');
    await page.getByRole('dialog').getByRole('button', { name: 'Keep it on' }).click();
    await page.getByRole('button', { name: 'Remove the Claude key' }).click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await scan(theme, 'ask-remove-key-confirm');
    await reach('ask_kept');
    await expect(page.getByText('Ask is off. The Claude key, the pairing and any model are kept on this computer.')).toBeVisible();
    await scan(theme, 'ask-kept');
    await reach('ask_card', true);
    await expect(page.getByRole('button', { name: 'Use it' })).toBeVisible();
    await scan(theme, 'model-card');
    await gatewaySays(page, 'ollama_held');
    await page.getByRole('button', { name: 'Use it' }).click();
    await expect(page.getByRole('progressbar', { name: 'Downloading Ollama' })).toBeVisible();
    await scan(theme, 'model-changing');
    await gatewaySays(page, 'ollama_go');
    await page.getByRole('button', { name: 'Download the sorting model, 6.6 GB' }).click();
    await expect(page.getByText('Downloading', { exact: true })).toBeVisible();
    await gatewaySays(page, 'pull_45');
    await expect(page.getByRole('progressbar', { name: 'Downloading' })).toBeVisible();
    await scan(theme, 'model-downloading');
    await reach('ask_app', true);
    await expect(page.getByRole('button', { name: 'Check for Ollama' })).toBeVisible();
    await scan(theme, 'model-app');
    await gatewaySays(page, 'ollama_app');
    await page.getByRole('button', { name: 'Check for Ollama' }).click();
    await expect(page.getByRole('button', { name: "Use Ollama's app" })).toBeVisible();
    await scan(theme, 'model-app-found');
    await reach('ask_linux', true);
    await expect(page.getByText('Needs a graphics card. Your rules and Review sort without one.')).toBeVisible();
    await scan(theme, 'model-linux');
    await reach('ask_adopted');
    await expect(page.getByText("This install's gateway is set in its own files.")).toBeVisible();
    await scan(theme, 'ask-adopted');
  }
  expect(found).toEqual([]);
});

test('under reduced motion the smoke and every line show their finished state', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await openAsk(page, 'ask_on');
  await expect(page.getByText('Ask is on.')).toBeVisible();
  const marks = page.locator('.drawn-check__path');
  await expect(marks).toHaveCount(6);
  for (const m of await marks.all()) await expect(m).toHaveCSS('stroke-dashoffset', '0px');
  await expect(page.locator('.manager-dots')).toHaveCount(0);
  await expect(page.locator('.scene__puff')).toHaveCount(3);
  expect(await page.evaluate(() => document.getAnimations().length)).toBe(0);
});

// Restore on a new computer (project 3c): the window points Steward at the folder, Steward's own first run takes the key.
const FOLDER = '/home/alex/backups';
const restoreHeading = (page: Page) => page.getByRole('heading', { level: 1, name: 'Restore from a backup' });
const CAN_READ = `Steward can read ${FOLDER}. It can't change anything there.`;
const KEY_PAGE = /^http:\/\/localhost:8420\/setup\?from=manager&restore=1#Kq7t{40}$/;

async function restoreSays(page: Page, state: 'none' | 'waiting' | 'done' | 'failed') {
  const r = await page.request.post(`${BASE}/_e2e/restore`, { data: { state }, headers: { Origin: BASE } });
  expect(r.status()).toBe(204);
}

// The window on a computer with Steward running and nobody's account in it, opened on Restore from a backup.
async function openRestore(page: Page, name = 'restore_new') {
  await scenario(page, name);
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Check this computer' }).click();
  await expect(computer(page)).toBeVisible();
  await page.getByRole('button', { name: 'Restore from a backup' }).click();
  await expect(restoreHeading(page)).toBeVisible();
}

async function useFolder(page: Page) {
  await page.getByLabel('Folder with your backups').fill(FOLDER);
  await page.getByRole('button', { name: 'Use this folder' }).click();
  await expect(page.getByText(CAN_READ)).toBeVisible();
}

test('restore on a new computer: the folder, the key button, then the books are back', async ({ page }) => {
  await recordOpens(page);
  await openRestore(page);
  await useFolder(page);
  await expect(page.getByText(/^2 backups, the newest from /)).toBeVisible();
  await page.getByRole('button', { name: 'Enter your spare key' }).click();
  // The page that opens is this computer's Steward, on its restore screen; this window never asks for the key.
  await expect.poll(() => opened(page)).toHaveLength(1);
  const [[url, target, features]] = (await opened(page)) as [[string, string, string]];
  expect(url).toMatch(KEY_PAGE);
  expect([target, features]).toEqual(['_blank', 'noopener']);
  await expect(page.getByText('Opened in your browser.')).toBeVisible();
  await restoreSays(page, 'waiting');
  await expect(page.getByText('Restoring your books', { exact: true })).toBeVisible();
  await restoreSays(page, 'done');
  await expect(page.getByText('Your books are back. Sign in with the account you had.')).toBeVisible();
  await expect(page.getByText("This computer's empty Steward was replaced.")).toBeVisible();
  await expect(page.getByText(CAN_READ)).toBeVisible();                 // the lines stay
  await expect(page.getByText(`Steward can still read ${FOLDER}.`)).toBeVisible();
  await expect(page.getByText('Restarts Steward once.')).toBeVisible();
  await page.getByRole('button', { name: 'Stop reading it' }).click();
  await expect(page.getByText(`Steward can still read ${FOLDER}.`)).toHaveCount(0);
  await expect(page.getByText('Your books are back. Sign in with the account you had.')).toBeVisible();
  const view = (await (await page.request.get(`${BASE}/api/restore-from`, { headers: { 'X-Steward-Setup-Token': E2E_TOKEN } })).json()) as { folder: string | null };
  expect(view.folder).toBeNull();
});

test('a restore that failed says why and that this Steward is still empty', async ({ page }) => {
  await openRestore(page, 'restore_new_failed');
  await expect(page.getByRole('alert')).toHaveText("That key doesn't open this backup. Nothing changed.");
  await expect(page.getByText('This Steward is still empty.')).toBeVisible();
  await expect(page.getByText(CAN_READ)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Enter your spare key' })).toBeVisible();
});

test('a bound folder with Steward stopped: the window claims nothing of it, and Stop reading it unbinds it', async ({ page }) => {
  await openRestore(page, 'restore_new_stopped');
  await expect(page.getByText(`Steward isn't running. If ${FOLDER} was moved or its drive unplugged, put it back or stop reading it.`)).toBeVisible();
  await expect(page.getByText(CAN_READ)).toHaveCount(0);
  await expect(page.getByText('No backups in that folder.')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Enter your spare key' })).toHaveCount(0);
  await expect(page.getByText('Restarts Steward once.')).toBeVisible();
  await page.getByRole('button', { name: 'Stop reading it' }).click();
  await expect(page.getByLabel('Folder with your backups')).toBeVisible();         // Steward runs again, with no folder
  const view = (await (await page.request.get(`${BASE}/api/restore-from`, { headers: { 'X-Steward-Setup-Token': E2E_TOKEN } })).json()) as { folder: string | null; running: boolean };
  expect([view.folder, view.running]).toEqual([null, true]);
});

test('a restore that stopped partway: the window says why Steward is stopped, and Finish the restore brings the books back', async ({ page }) => {
  const bodies: string[] = [];
  page.on('request', (r) => { if (r.method() !== 'GET') bodies.push(`${new URL(r.url()).pathname} ${r.postData() ?? ''}`); });
  await scenario(page, 'restore_new_halted');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(page.getByText('Steward is stopped.')).toBeVisible();
  await expect(page.getByRole('alert')).toHaveText("A restore from a backup stopped partway, so Steward can't start.");
  await page.getByRole('button', { name: 'Restore from a backup' }).click();
  await expect(restoreHeading(page)).toBeVisible();
  await expect(page.getByRole('alert')).toHaveText("The restore didn't finish this time. Nothing was deleted. Steward tries again when it next starts.");
  await expect(page.getByText('This Steward is still empty.')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Enter your spare key' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Stop reading it' })).toHaveCount(0);
  await expect(page.locator('input:not([type=hidden]), textarea')).toHaveCount(0);
  expect(await stewardRunning(page)).toBe(false);
  await page.getByRole('button', { name: 'Finish the restore' }).click();
  await expect(page.getByText('Your books are back. Sign in with the account you had.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Finish the restore' })).toHaveCount(0);
  expect(await stewardRunning(page)).toBe(true);
  expect(bodies).toEqual(['/api/restore-from/finish ']);          // it sent nothing: no key, no folder
});

test('a restore Steward cannot finish: it stays stopped, with the one line to show someone who can help', async ({ page }) => {
  await scenario(page, 'restore_new_stuck');
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Restore from a backup' }).click();
  await expect(page.getByRole('alert')).toHaveText('The restore stopped partway and cannot finish on its own. Nothing was deleted. Follow "A restore that stopped partway" in docs/guides/backups.md.');
  await page.getByRole('button', { name: 'Finish the restore' }).click();
  await expect(page.getByText("Steward couldn't finish the restore, so it stays stopped. Nothing was deleted. Show this line to someone who can help:")).toBeVisible();
  await expect(page.getByText('steward restore --resume refused (interrupted). See "A restore that stopped partway" in docs/guides/backups.md.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Start Steward' })).toHaveCount(0);
  expect(await stewardRunning(page)).toBe(false);
});

test('the window has no field for a spare key and sends none', async ({ page }) => {
  await recordOpens(page);
  const bodies: string[] = [];
  page.on('request', (r) => { if (r.method() !== 'GET') bodies.push(`${new URL(r.url()).pathname} ${r.postData() ?? ''}`); });
  const fields = page.locator('input:not([type=hidden]), textarea');
  await openRestore(page);
  await expect(fields).toHaveCount(1);                  // the folder's
  await useFolder(page);
  await page.getByRole('button', { name: 'Enter your spare key' }).click();
  await expect(page.getByText('Opened in your browser.')).toBeVisible();
  await expect(fields).toHaveCount(0);
  await restoreSays(page, 'waiting');
  await expect(page.getByText('Restoring your books', { exact: true })).toBeVisible();
  await restoreSays(page, 'done');
  await expect(page.getByText('Your books are back. Sign in with the account you had.')).toBeVisible();
  await expect(fields).toHaveCount(0);
  expect(bodies.length).toBeGreaterThan(0);
  expect(bodies.filter((b) => /key/i.test(b.replace('/api/restore-from/link', '')))).toEqual([]);
});

test("a finished update says the old images were removed, and Docker Desktop's sign-in setting is named", async ({ page }) => {
  await scenario(page, 'desktop');
  await page.goto(`/#${E2E_TOKEN}`);
  const setting = page.getByText(/To start it with your computer, turn on Start Docker Desktop when you sign in to your computer, in its Settings, under General\./);
  await expect(setting).toBeVisible();
  const link = page.getByRole('link', { name: 'Docker Desktop', exact: true });
  await expect(link).toHaveAttribute('href', 'https://docs.docker.com/desktop/settings-and-maintenance/settings/');
  await expect(link).toHaveAttribute('target', '_blank');
  await page.getByRole('button', { name: 'Update' }).click();
  await expect(page.getByText('Started Steward 0.3.0')).toBeVisible();
  await expect(page.getByText("Removed the previous version's images.")).toBeVisible();
  await page.getByRole('button', { name: 'Back to Steward' }).click();
  await expect(setting).toBeVisible();
});

test('Restore from a backup and the old-images line have no axe violations, dark and light', async ({ page }) => {
  const found: { theme: string; screen: string; id: string; nodes: string[] }[] = [];
  const scan = async (theme: string, screen: string) => {
    const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
    found.push(...violations.map((v) => ({ theme, screen, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
  };
  for (const [theme, phase] of THEMES) {
    await scenario(page, 'restore_new');
    await page.goto(`${BASE}/assets/none`);
    await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
    await page.getByRole('button', { name: 'Check this computer' }).click();
    await expect(computer(page)).toBeVisible();
    await page.getByRole('button', { name: 'Restore from a backup' }).click();
    await expect(page.getByLabel('Folder with your backups')).toBeVisible();
    await scan(theme, 'folder');
    await useFolder(page);
    await scan(theme, 'folder-bound');
    await page.getByRole('button', { name: 'Enter your spare key' }).click();
    await expect(page.getByText('Opened in your browser.')).toBeVisible();
    await restoreSays(page, 'waiting');
    await expect(page.getByText('Restoring your books', { exact: true })).toBeVisible();
    await scan(theme, 'restoring');
    await restoreSays(page, 'done');
    await expect(page.getByText('Your books are back. Sign in with the account you had.')).toBeVisible();
    await scan(theme, 'done');
    await scenario(page, 'restore_new_failed');
    await page.goto(`${BASE}/assets/none`);
    await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
    await page.getByRole('button', { name: 'Check this computer' }).click();
    await page.getByRole('button', { name: 'Restore from a backup' }).click();
    await expect(page.getByText('This Steward is still empty.')).toBeVisible();
    await scan(theme, 'failed');
    await scenario(page, 'restore_new_stopped');
    await page.goto(`${BASE}/assets/none`);
    await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
    await page.getByRole('button', { name: 'Check this computer' }).click();
    await page.getByRole('button', { name: 'Restore from a backup' }).click();
    await expect(page.getByRole('button', { name: 'Stop reading it' })).toBeVisible();
    await scan(theme, 'stopped-folder-bound');
    await scenario(page, 'desktop');
    await page.goto(`${BASE}/assets/none`);
    await open(page, `${BASE}/#${E2E_TOKEN}`, theme, phase);
    await expect(page.getByText('Steward 0.3.0 is out.')).toBeVisible();
    await scan(theme, 'installed-desktop');
    await page.getByRole('button', { name: 'Update' }).click();
    await expect(page.getByText("Removed the previous version's images.")).toBeVisible();
    await scan(theme, 'updated');
  }
  expect(found).toEqual([]);
});

test('under reduced motion the restore lines show their finished state', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await openRestore(page);
  await useFolder(page);
  await page.getByRole('button', { name: 'Enter your spare key' }).click();
  await restoreSays(page, 'waiting');
  await expect(page.getByText('Restoring your books', { exact: true })).toBeVisible();
  await expect(page.locator('.manager-line .manager-dots')).toBeVisible();      // the dots stay, still
  expect(await page.evaluate(() => document.getAnimations().length)).toBe(0);
  await restoreSays(page, 'done');
  await expect(page.getByText('Your books are back. Sign in with the account you had.')).toBeVisible();
  await expect(page.getByText(CAN_READ)).toBeVisible();
  expect(await page.evaluate(() => document.getAnimations().length)).toBe(0);
});

// Project 8: ready for a friend. The kept window, the words for each new state, and what each does on a phone and a laptop.

const REOPEN = ['Open Docker Desktop.', 'Under Containers, press the play button beside steward-manager.', 'Open its Logs and open the address at the bottom.'];
const noCode = (page: Page) => page.getByRole('heading', { level: 1, name: "Open Steward's setup window" });
const closedPage = (page: Page) => page.getByRole('heading', { level: 1, name: "Steward's setup window is closed" });
const RELEASE_NOTES = 'https://github.com/steward-money/steward/releases/latest';
const ANTHROPIC_BILLING = 'https://console.anthropic.com/settings/billing';
const ADMIN_MACHINES = 'https://login.tailscale.com/admin/machines';
const WINDOW_REPLACED = "This setup window updated too, and closes in two minutes, or when whatever is still going here ends. After that, press the play button beside steward-manager in Docker Desktop to open the new one. If Docker says port 8425 is already allocated, this one hasn't closed yet, so wait a moment and press play again.";
const COMMAND_PROMPT = "The line was pasted into Command Prompt, which couldn't say where your Documents folder is.";
const DISK_FULL = 'This computer ran out of disk space during the download. Free some space, then try again.';
const UNCHECKED = "Steward couldn't check the download's signature just now, so it was removed and nothing was started. Check this computer's connection, then try again.";
const SIGNS_OUT = /^Tailscale signs this computer out on May 20, 2027\. So phones keep working, turn off key expiry for steward in admin console\.$/;
const KEY_BILLING = 'Saved. Anthropic says this account has no credits yet. Add some, then Ask can answer.';

/** The window's page again in a world a scenario just set: the same address with the same code is no new load. */
async function reopen(page: Page) {
  await page.goto(`${BASE}/assets/none`);
  await page.goto(`${BASE}/#${E2E_TOKEN}`);
}

/** Closes the window once the page's own opening request (its look at updates) is over, so none is in flight to find it
 *  closed: the page learns of it from the next request a person makes. */
async function windowCloses(page: Page) {
  await page.waitForFunction(() => performance.getEntriesByType('resource').some((e) => new URL(e.name).pathname === '/api/update'));
  const r = await page.request.post(`${BASE}/_e2e/window`, { data: { say: 'close' }, headers: { Origin: BASE } });
  expect(r.status()).toBe(204);
}

/** Says each way back into the window, from Docker Desktop first and the terminal only after them. */
async function sayHowToOpen(page: Page) {
  await expect(page.getByRole('main').getByRole('listitem')).toHaveText(REOPEN);
  await expect(page.getByRole('link', { name: 'Docker Desktop' })).toHaveAttribute('href', 'https://www.docker.com/products/docker-desktop/');
  const body = await page.getByRole('main').innerText();
  expect(body.indexOf(REOPEN[2])).toBeLessThan(body.indexOf('Started from a terminal? The address is the last thing it printed.'));
  await expect(page.getByText('The address carries a code that changes each time the window starts.')).toBeVisible();
  await expect(page.getByRole('link', { name: "Steward's release notes" })).toHaveAttribute('href', RELEASE_NOTES);
}

test('the fixed address with no code says how to open the window, and asks the API nothing it would be refused', async ({ page }) => {
  const asked: string[] = [];
  page.on('request', (r) => { if (new URL(r.url()).pathname.startsWith('/api/')) asked.push(r.url()); });
  await scenario(page, 'no_token');
  await page.goto('/');
  await expect(noCode(page)).toBeVisible();
  await sayHowToOpen(page);
  await expect(page.getByRole('button')).toHaveCount(0);
  expect(asked).toEqual([]);
});

test('a code from an earlier start lands on the same help', async ({ page }) => {
  await scenario(page, 'stale_token');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(noCode(page)).toBeVisible();
  await sayHowToOpen(page);
});

test('when the window closes itself the page says so and how to open it again', async ({ page }) => {
  await scenario(page, 'closed');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(page.getByText('Steward is running.')).toBeVisible();
  await windowCloses(page);
  await page.getByRole('button', { name: 'Check this computer' }).click();       // the next request finds no window
  await expect(closedPage(page)).toBeVisible();
  await expect(page.getByText('It closes itself after 15 minutes with nothing going. Steward keeps running.')).toBeVisible();
  await sayHowToOpen(page);
  // The next scenario is a window that is open again.
  await scenario(page, 'own');
  await reopen(page);
  await expect(page.getByText('Steward is running.')).toBeVisible();
});

test('the overview names no minutes', async ({ page }) => {
  await scenario(page, 'fresh');
  await page.goto(`/#${E2E_TOKEN}`);
  await expect(overview(page)).toBeVisible();
  await expect(page.getByText('All on this computer.')).toBeVisible();
  expect(await page.getByRole('main').innerText()).not.toMatch(/\bminutes?\b|\bmin\b/i);
});

test('a start from Command Prompt finishes, says copies are inside Docker, and opens Backups from Choose a folder', async ({ page }) => {
  await scenario(page, 'start_command_prompt');
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Start' }).click();
  await expect(page.getByText(`Copies are kept inside Docker for now. ${COMMAND_PROMPT}`)).toBeVisible();
  await expect(page.getByRole('alert')).toHaveCount(0);                       // the start did not fail
  await page.getByRole('button', { name: 'Choose a folder' }).click();
  await expect(backupsPage(page)).toBeVisible();
  expect(await stewardRunning(page)).toBe(true);
});

test('a full disk and an unchecked signature each get their own words at Start', async ({ page }) => {
  await scenario(page, 'start_disk_full');
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Start' }).click();
  await expect(page.getByRole('alert')).toHaveText(DISK_FULL);
  await expect(page.getByRole('alert')).not.toContainText('ghcr.io');       // a full disk is not a network problem
  await expect(page.getByRole('button', { name: 'Try again' })).toBeVisible();
  expect(await stewardRunning(page)).toBe(false);
  await scenario(page, 'start_unchecked');
  await reopen(page);
  await page.getByRole('button', { name: 'Start' }).click();
  await expect(page.getByRole('alert')).toHaveText(UNCHECKED);
  await expect(page.getByRole('button', { name: 'Try again' })).toBeVisible();
  await expect(page.getByText('Started', { exact: true })).toHaveCount(0);
  expect(await stewardRunning(page)).toBe(false);
});

const phoneIsOn = async (page: Page) =>
  ((await (await page.request.get(`${BASE}/api/state`, { headers: { 'X-Steward-Setup-Token': E2E_TOKEN } })).json()) as { phone: { on: boolean } }).phone.on;

test('a numbered name holds phone access before the move; Check again, then Use this name behind a confirm', async ({ page }) => {
  await openPhone(page, 'phone_name_taken');
  await page.getByRole('button', { name: 'Turn on phone access' }).click();
  await expect(page.getByText('Another device on your Tailscale network is already called steward, so this one is steward-1. It is probably your old computer.')).toBeVisible();
  const fix = page.getByText(/^To keep the address your phones know: in admin console, remove the old steward, then rename this one to steward\. Then check again\.$/);
  await expect(fix).toBeVisible();
  await expect(fix.getByRole('link', { name: 'admin console' })).toHaveAttribute('href', ADMIN_MACHINES);
  expect(await phoneIsOn(page)).toBe(false);                                 // nothing moved to the numbered name
  await page.getByRole('button', { name: 'Check again' }).click();           // the old one is still there
  await expect(page.getByText(/is already called steward, so this one is steward-1/)).toBeVisible();
  await page.getByRole('button', { name: 'Use steward-1 instead' }).click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText('Passkeys made at the old address stop working, and anyone you invited needs a new invite.')).toBeVisible();
  await sheet.getByRole('button', { name: 'Cancel' }).click();
  await expect(sheet).toBeHidden();
  expect(await phoneIsOn(page)).toBe(false);
  await page.getByRole('button', { name: 'Use steward-1 instead' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Use steward-1 instead' }).click();
  await expect(page.getByText('Steward is on your network')).toBeVisible();
  await expect(page.getByText('https://steward-1.tail0e2e.ts.net')).toBeVisible();
});

test('with the old computer gone, Check again goes on under the name steward', async ({ page }) => {
  await openPhone(page, 'phone_name_taken');
  await page.getByRole('button', { name: 'Turn on phone access' }).click();
  await expect(page.getByText(/is already called steward, so this one is steward-1/)).toBeVisible();
  await sidecarSays(page, 'https_on');
  await page.getByRole('button', { name: 'Check again' }).click();
  await expect(page.getByText('Steward is on your network')).toBeVisible();
  await expect(page.getByText(ADDRESS)).toBeVisible();
});

test('the sign-out date shows with its link once phone access is on', async ({ page }) => {
  await openPhone(page, 'phone_expiry');
  await expect(page.getByText(ADDRESS)).toBeVisible();
  const line = page.getByText(SIGNS_OUT);
  await expect(line).toBeVisible();
  await expect(line.getByRole('link', { name: 'admin console' })).toHaveAttribute('href', ADMIN_MACHINES);
  await scenario(page, 'phone_on');                                           // no date from Tailscale: nothing said
  await reopen(page);
  await phoneRow(page, 'phone_on').click();
  await expect(page.getByText(ADDRESS)).toBeVisible();
  await expect(page.getByText(/signs this computer out/)).toHaveCount(0);
});

test('too little memory says how much Docker has and offers no download', async ({ page }) => {
  await openAsk(page, 'ask_low_memory_windows');
  await page.getByRole('button', { name: 'Add Ask' }).click();
  await expect(page.getByText('Docker has 4 GB here; Ask needs 6.')).toBeVisible();
  const next = page.getByText(/^Docker gets half of this computer's memory unless that was changed, so a computer with less than 12 GB can't run Ask\. With more, raise it in WSL Settings, under Memory and processor\.$/);
  await expect(next).toBeVisible();
  await expect(next.getByRole('link', { name: 'WSL Settings' })).toHaveAttribute('href', 'https://learn.microsoft.com/windows/wsl/wsl-config');
  await expect(page.getByText(/Downloaded the gateway|Downloading the gateway/)).toHaveCount(0);
  expect(await page.getByRole('main').innerText()).not.toContain('Ask needs 6 GB of memory for Docker.');
});

test('a key with no credits is saved and says where to add them', async ({ page }) => {
  await openAsk(page, 'ask_billing');
  const advice = page.getByText("New to Anthropic's API? Make a Console account and add credits before you make a key.");
  await expect(advice).toBeVisible();
  await expect(advice.getByRole('link', { name: 'add credits' })).toHaveAttribute('href', ANTHROPIC_BILLING);
  await saveKey(page);
  const saved = page.getByText(KEY_BILLING);
  await expect(saved).toBeVisible();
  await expect(saved.getByRole('link', { name: 'Add some' })).toHaveAttribute('href', ANTHROPIC_BILLING);
  await expect(page.getByRole('button', { name: 'Show the code' })).toBeVisible();      // the key was kept: the next step is open
});

test('after an update that replaced the window there is no line to copy; after one that could not, there is', async ({ page }) => {
  await scenario(page, 'update_replaced');
  await page.goto(`/#${E2E_TOKEN}`);
  await page.getByRole('button', { name: 'Update' }).click();
  await expect(page.getByText('Started Steward 0.3.0')).toBeVisible();
  await expect(page.getByText(WINDOW_REPLACED)).toBeVisible();
  await expect(page.getByText('Next time, start setup with this line:')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Copy the line' })).toHaveCount(0);
  await scenario(page, 'update_kept');
  await reopen(page);
  await page.getByRole('button', { name: 'Update' }).click();
  await expect(page.getByText('Started Steward 0.3.0')).toBeVisible();
  await expect(page.getByText('Next time, start setup with this line:')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Copy the line' })).toBeVisible();
  await expect(page.getByText(WINDOW_REPLACED)).toHaveCount(0);
});

// Every new state, reached the way a person reaches it. `themed` opens it in a theme, as the axe checks do.
type Themed = readonly [string, string] | undefined;
async function visit(page: Page, name: string, themed: Themed, token = true) {
  await scenario(page, name);
  await page.goto(`${BASE}/assets/none`);
  await page.evaluate(() => sessionStorage.clear());       // the tab kept the last state's code
  const url = token ? `${BASE}/#${E2E_TOKEN}` : `${BASE}/`;
  if (themed) await open(page, url, themed[0], themed[1]);
  else await page.goto(url);
}
const NEW_STATES: [string, (page: Page, themed: Themed) => Promise<void>][] = [
  ['no-code', async (page, t) => { await visit(page, 'no_token', t, false); await expect(noCode(page)).toBeVisible(); }],
  ['stale-code', async (page, t) => { await visit(page, 'stale_token', t); await expect(noCode(page)).toBeVisible(); }],
  ['closed', async (page, t) => {
    await visit(page, 'closed', t);
    await expect(page.getByText('Steward is running.')).toBeVisible();
    await windowCloses(page);
    await page.getByRole('button', { name: 'Check this computer' }).click();
    await expect(closedPage(page)).toBeVisible();
  }],
  ['start-command-prompt', async (page, t) => {
    await visit(page, 'start_command_prompt', t);
    await page.getByRole('button', { name: 'Start' }).click();
    await expect(page.getByText(COMMAND_PROMPT)).toBeVisible();
    await expect(page.getByRole('button', { name: 'Choose a folder' })).toBeVisible();
  }],
  ['start-disk-full', async (page, t) => {
    await visit(page, 'start_disk_full', t);
    await page.getByRole('button', { name: 'Start' }).click();
    await expect(page.getByRole('alert')).toHaveText(DISK_FULL);
  }],
  ['start-unchecked', async (page, t) => {
    await visit(page, 'start_unchecked', t);
    await page.getByRole('button', { name: 'Start' }).click();
    await expect(page.getByRole('alert')).toHaveText(UNCHECKED);
  }],
  ['backups-same-computer', async (page, t) => {
    await visit(page, 'backups', t);
    await page.getByRole('button', { name: 'Backups', exact: true }).click();
    await page.getByRole('button', { name: 'Change' }).click();
    await page.getByRole('button', { name: 'Use this folder' }).click();
    await expect(page.getByText('This folder is on this computer. Keep a copy somewhere else too.')).toBeVisible();
  }],
  ['phone-name-taken', async (page, t) => {
    await visit(page, 'phone_name_taken', t);
    await phoneRow(page, 'phone_name_taken').click();
    await page.getByRole('button', { name: 'Turn on phone access' }).click();
    await expect(page.getByRole('button', { name: 'Use steward-1 instead' })).toBeVisible();
  }],
  ['phone-sign-out-date', async (page, t) => {
    await visit(page, 'phone_expiry', t);
    await phoneRow(page, 'phone_expiry').click();
    await expect(page.getByText(SIGNS_OUT)).toBeVisible();
  }],
  ['ask-memory-windows', async (page, t) => {
    await visit(page, 'ask_low_memory_windows', t);
    await reachAsk(page, 'ask_low_memory_windows');
    await page.getByRole('button', { name: 'Add Ask' }).click();
    await expect(page.getByText('Docker has 4 GB here; Ask needs 6.')).toBeVisible();
  }],
  ['ask-key-new', async (page, t) => {
    await visit(page, 'ask_billing', t);
    await reachAsk(page, 'ask_billing');
    await expect(page.getByText(/^New to Anthropic's API\?/)).toBeVisible();
  }],
  ['ask-no-credits', async (page, t) => {
    await visit(page, 'ask_billing', t);
    await reachAsk(page, 'ask_billing');
    await saveKey(page);
    await expect(page.getByText(KEY_BILLING)).toBeVisible();
  }],
  ['update-replaced', async (page, t) => {
    await visit(page, 'update_replaced', t);
    await page.getByRole('button', { name: 'Update' }).click();
    await expect(page.getByText(WINDOW_REPLACED)).toBeVisible();
  }],
  ['update-kept', async (page, t) => {
    await visit(page, 'update_kept', t);
    await page.getByRole('button', { name: 'Update' }).click();
    await expect(page.getByText('Next time, start setup with this line:')).toBeVisible();
  }],
];

test('the new window states have no axe violations, phone and laptop, dark and light', async ({ page }) => {
  test.setTimeout(240_000);              // a dozen states in two themes, each reached from its own scenario
  const found: { theme: string; screen: string; id: string; nodes: string[] }[] = [];
  for (const themed of THEMES) {
    for (const [name, reach] of NEW_STATES) {
      await reach(page, themed);
      const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
      found.push(...violations.map((v) => ({ theme: themed[0], screen: name, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
    }
  }
  expect(found).toEqual([]);
});

test('under reduced motion every new state shows its finished form', async ({ page }) => {
  test.setTimeout(180_000);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  for (const [name, reach] of NEW_STATES) {
    await reach(page, undefined);
    expect(await page.evaluate(() => document.getAnimations().length), name).toBe(0);
  }
});

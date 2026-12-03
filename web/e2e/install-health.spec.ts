import AxeBuilder from '@axe-core/playwright';
import { expect, test } from '@playwright/test';
import { restoreVault } from './fixtures';
import { open, signIn, THEMES } from './open-screen';
import { INSTALL_PORT } from './ports';

// The card on Home for whoever looks after Steward (project 8, Task 11), on an install the setup window made
// (server.sh's `window` household): no backup folder, the spare key never shown, and a notice from the window that
// 0.9.0 is out. alex manages it; vera is a viewer. Nothing here changes what another test reads: Remind me later is
// always put back with Undo.

const AT = `http://localhost:${INSTALL_PORT}`;
const TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];
const BACKUPS_INSIDE = "Backups are kept inside Docker, beside your books. Choose a folder in Steward's setup window.";
const SPARE_KEY = "Your spare key isn't saved yet. If this computer is lost or Docker Desktop is reset, a backup can't be opened without it.";

test.use({ baseURL: AT });

// This household has no keeper to put back: nothing here changes what another test reads (Remind me later is put back with
// Undo). The demo vault is not used, and is put back as every spec's beforeAll does (the determinism ratchet asks for it).
test.beforeAll(async () => { await restoreVault(); });

const card = (page: import('@playwright/test').Page) => page.getByRole('heading', { level: 2, name: 'Looking after Steward' });
const line = (page: import('@playwright/test').Page, key: string) => page.getByTestId(`install-health-${key}`);

test('Home shows the card to whoever manages the install: backups inside Docker, the spare key, a newer release', async ({ page }) => {
  await signIn(page, AT);
  await page.goto('/');
  await expect(card(page)).toBeVisible();
  await expect(line(page, 'backups_inside')).toContainText(BACKUPS_INSIDE);
  await expect(line(page, 'spare_key')).toContainText(SPARE_KEY);
  await expect(line(page, 'spare_key').getByRole('link', { name: 'Save it' })).toHaveAttribute('href', '/b/ours/settings/spare-key');
  await expect(line(page, 'update')).toContainText('Steward 0.9.0 is out.');
  await expect(line(page, 'update').getByRole('link', { name: "What's new" })).toHaveAttribute('href', 'https://github.com/steward-money/steward/releases/tag/v0.9.0');
  // The ones that need the person are not offered a way to wait; the others are.
  await expect(line(page, 'backups_inside').getByRole('button')).toHaveCount(0);
  await expect(line(page, 'spare_key').getByRole('button', { name: 'Remind me later' })).toBeVisible();
  await expect(line(page, 'update').getByRole('button', { name: 'Got it' })).toBeVisible();
  await expect(page.getByTestId('install-health-phone')).toHaveCount(0);       // Tailscale told the window of no sign-out day
});

test('How to open it shows the three steps under a line that names the setup window', async ({ page }) => {
  await signIn(page, AT);
  await page.goto('/');
  const backups = line(page, 'backups_inside');
  await expect(backups).toContainText(BACKUPS_INSIDE);
  const help = backups.getByText('How to open it');
  await expect(help).toBeVisible();
  const sentence = await backups.getByText(BACKUPS_INSIDE).boundingBox();
  await help.click();
  await expect(backups.getByText('On the computer Steward runs on:')).toBeVisible();
  await expect(backups.getByRole('listitem')).toHaveText([
    'Open Docker Desktop.', 'Under Containers, press the play button beside steward-manager.', 'Open its Logs and open the address at the bottom.']);
  await expect(backups.getByText('It closes itself after 15 minutes with nothing going.')).toBeVisible();
  await expect(backups.getByRole('link', { name: 'More in the guide' })).toHaveAttribute('target', '_blank');
  const steps = await backups.getByText('On the computer Steward runs on:').boundingBox();
  expect(steps!.y).toBeGreaterThan(sentence!.y);                  // the steps are under the sentence that names the window
});

test('Remind me later hides the spare key line and Undo brings it back', async ({ page }) => {
  await signIn(page, AT);
  await page.goto('/');
  await expect(line(page, 'spare_key')).toBeVisible();
  await line(page, 'spare_key').getByRole('button', { name: 'Remind me later' }).click();
  await expect(line(page, 'spare_key')).toHaveCount(0);
  await expect(page.getByText("I'll remind you in a month.").first()).toBeVisible();
  await expect(line(page, 'backups_inside')).toBeVisible();                   // nothing else went with it
  await page.getByRole('button', { name: 'Undo' }).click();
  await expect(line(page, 'spare_key')).toContainText(SPARE_KEY);
  await page.reload();                                                         // and it is the server that holds it
  await expect(line(page, 'spare_key')).toBeVisible();
});

test('a member who does not manage the install sees no card', async ({ page }) => {
  const asked = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/install-health');
  const login = await page.request.post('/api/auth/login', { data: { username: 'vera', password: 'pw-viewer-window-2026', device_label: 'e2e' } });
  expect(login.ok()).toBeTruthy();
  await page.goto('/');
  expect((await asked).status()).toBe(404);
  await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Home' })).toBeVisible();
  await expect(card(page)).toHaveCount(0);
  await expect(page.getByText('How to open it')).toHaveCount(0);
});

test('the card has no axe violations, phone and laptop, dark and light', async ({ page }) => {
  const found: { theme: string; id: string; nodes: string[] }[] = [];
  await signIn(page, AT);
  await page.goto('/');                       // an origin to write the theme setting on
  for (const [theme, phase] of THEMES) {
    await open(page, `${AT}/`, theme, phase);
    await expect(card(page)).toBeVisible();
    await line(page, 'backups_inside').getByText('How to open it').click();       // the help shown too
    await expect(line(page, 'backups_inside').getByRole('listitem')).toHaveCount(3);
    const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
    found.push(...violations.map((v) => ({ theme, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
  }
  expect(found).toEqual([]);
});

test('the card asks nothing outside Steward', async ({ page }) => {
  const outside: string[] = [];
  page.on('request', (r) => {
    const u = new URL(r.url());
    if (u.protocol.startsWith('http') && u.origin !== AT) outside.push(r.url());
  });
  await signIn(page, AT);
  const answered = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/install-health');
  await page.goto('/');
  await answered;
  await expect(card(page)).toBeVisible();
  expect(outside).toEqual([]);
});

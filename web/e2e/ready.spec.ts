import { expect, test } from '@playwright/test';
import { DEMO, GATEWAY, loginAs, restoreVault, shown, waitForGateway } from './fixtures';
import { INSTALL_PORT } from './ports';

test.describe.serial('Get Steward ready', () => {
  test.beforeAll(async () => { await restoreVault(); });

  test('a manager sees eight rows; settings env owns are read-only; email is set up and tested', async ({ page }) => {
    await loginAs(page, 'alex');
    await page.goto('/b/ours/settings/ready');
    await expect(page.getByRole('heading', { name: 'Get Steward ready', level: 2 })).toBeVisible();
    await expect(page.getByTestId('ready-row')).toHaveCount(8);
    await expect(page.getByText('Set in your settings file (STEWARD_GATEWAY_NAME)')).toBeVisible();
    await page.getByTestId('ready-row').filter({ hasText: 'Email' }).click();
    await page.getByLabel('Host').fill('smtp.example.com');
    await page.getByLabel('User').fill('steward@example.com');
    await page.getByLabel('Password').fill(['e2e', 'mail', 'pass'].join('-'));
    await page.getByLabel('From').fill('steward@example.com');
    await page.getByRole('button', { name: 'Save' }).first().click();
    await expect(shown(page, 'Saved.')).toBeVisible();
    await page.getByRole('button', { name: 'Send a test', exact: true }).click();
    await expect(shown(page, /^Sent to .+\. Check your inbox\.$/)).toBeVisible();
    await expect(page.getByTestId('ready-row').filter({ hasText: 'Email' })).toHaveClass(/is-done/);
  });

  test('someone who manages no household gets nothing', async ({ page }) => {
    await loginAs(page, 'vee-desktop', 'pw-viewer-demo-2026');
    expect((await page.request.get('/api/install/settings')).status()).toBe(404);
  });

  test('pairing again by code against the stand-in gateway', async ({ page }) => {
    await page.request.post(`${GATEWAY}/__e2e/arm`, { data: { code: 'K7M-4QX' } });
    await loginAs(page, 'alex');
    await page.goto('/b/ours/settings/ready');
    await page.getByTestId('ready-row').filter({ hasText: 'Ask' }).click();
    await page.getByRole('button', { name: 'Pair again' }).click();
    await page.getByRole('dialog').getByRole('button', { name: 'Pair', exact: true }).click();
    await page.getByLabel('Code').fill('AAA-AAA');
    await page.getByRole('button', { name: 'Pair', exact: true }).click();
    await expect(page.getByText("That code doesn't match. 4 tries left.")).toBeVisible();
    await page.getByLabel('Code').fill('k7m-4qx');
    await page.getByRole('button', { name: 'Pair', exact: true }).click();
    await expect(page.getByText('Paired with Zebra-Box.')).toBeVisible();
    await waitForGateway(page, 'ours', (s) => s.gateway.state === 'ok');
  });
});

// An install the setup window made (server.sh's `window` household, STEWARD_SETUP_WINDOW=1): nothing in the settings
// file for the person to edit, so no row sends them there, and the key row is the spare key.
test.describe('an install the setup window made', () => {
  test.use({ baseURL: `http://localhost:${INSTALL_PORT}` });

  test('on a window-made install the eighth row is Spare key and no row shows a settings-file line', async ({ page }) => {
    await loginAs(page, 'alex', DEMO.alex);
    await page.goto('/b/ours/settings/ready');
    await expect(page.getByRole('heading', { name: 'Get Steward ready', level: 2 })).toBeVisible();
    const rows = page.getByTestId('ready-row');
    await expect(rows).toHaveCount(8);
    const eighth = rows.nth(7);
    await expect(eighth).toContainText('Spare key');
    await expect(eighth).toContainText('Not saved yet. It opens a backup if this computer is lost or Docker Desktop is reset.');
    await expect(eighth).not.toContainText('Encryption key');
    // The rows that hold a settings-file line on a hand install are Secure address, Backups and the key: open Backups (a sheet
    // on a phone), then read what the page says and what Steward answered for all three. No line to add to a settings file, no .env, no docker compose, no key file
    // (a setting the install already has says where it is set, which is not a line to add).
    await rows.filter({ hasText: 'Backups' }).click();
    const text = await page.locator('body').innerText();
    expect(text).not.toMatch(/Add this line|\.env\b|docker compose|STEWARD_KEY_FILE/i);
    const answer = await page.request.get(`/api/b/ours/ready?origin=${encodeURIComponent(page.url().split('/b/')[0])}`);
    const said = (await answer.json()) as { rows: { key: string; lines: unknown[] }[] };
    expect(said.rows.filter((r) => ['key', 'address', 'backups'].includes(r.key)).map((r) => r.lines)).toEqual([[], [], []]);
    expect(JSON.stringify(said)).not.toMatch(/\.env\b|STEWARD_KEY_FILE/);
    await expect(page.locator('p', { hasText: "Copies are kept inside Docker, beside your books. Choose a folder in Steward's setup window." })).toBeVisible();     // the panel's, beside the row's own
    await expect(page.getByRole('heading', { name: 'This computer' })).toBeVisible();      // the machine check is asked for outside any book
    await expect(page.getByText('How to open it').first()).toBeVisible();
  });
});

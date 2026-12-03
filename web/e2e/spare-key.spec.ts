import { expect, test } from '@playwright/test';
import { DEMO, loginAs, restoreVault } from './fixtures';

// Settings, Spare key (simple install spec 8.3, claim S18): at localhost, a manager gives their password and a confirm,
// sees the key, saves it to a file, prints it, and is left with the line saying when it was shown.
test.beforeAll(async () => { await restoreVault(); });

test('Settings, Spare key: password and confirm, the key, saved to a file and printed, then the line that stays', async ({ page }) => {
  await loginAs(page, 'alex');
  await page.goto('/settings/spare-key');
  await page.getByRole('button', { name: 'Save my spare key' }).click();
  const sheet = page.getByRole('dialog', { name: 'Show your spare key?' });
  await sheet.getByLabel('Your password').fill('not-the-password');
  await sheet.getByRole('button', { name: 'Show my spare key' }).click();
  await expect(sheet.locator('.field__error')).toBeVisible();
  await sheet.getByLabel('Your password').fill(DEMO.alex);
  await sheet.getByRole('button', { name: 'Show my spare key' }).click();

  const groups = page.getByRole('list', { name: 'Your spare key, in groups of four' }).getByRole('listitem');
  await expect(groups).toHaveCount(16);
  const onScreen = (await groups.allInnerTexts()).join(' ');

  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Save to a file' }).click();
  const file = await download;
  expect(file.suggestedFilename()).toBe('steward-spare-key.txt');
  const decoder = new TextDecoder();
  let text = '';
  for await (const c of (await file.createReadStream()) as AsyncIterable<Uint8Array>) text += decoder.decode(c, { stream: true });
  expect(text.replace(/\s+/g, ' ')).toContain(onScreen);

  await page.evaluate(() => {
    const w = window as unknown as { printed: number };
    w.printed = 0;
    window.print = () => { w.printed += 1; };
  });
  await page.getByRole('button', { name: 'Print' }).click();
  expect(await page.evaluate(() => (window as unknown as { printed: number }).printed)).toBe(1);
  await page.emulateMedia({ media: 'print' });
  await expect(page.getByRole('heading', { name: 'Steward spare key' })).toBeVisible();
  await expect(page.getByText("A copy of Steward's encryption key.")).toBeVisible();
  await expect(groups.first()).toBeVisible();
  await expect(page.getByRole('heading', { name: /^Settings for/ })).toBeHidden();
  await page.emulateMedia({ media: 'screen' });

  await page.getByRole('button', { name: 'Done' }).click();
  await expect(groups).toHaveCount(0);
  await expect(page.getByText(/^Last shown .+\.$/)).toBeVisible();
});

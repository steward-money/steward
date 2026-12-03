import { test } from '@playwright/test';
import { loginAs, restoreVault } from './fixtures';
import { DEMO_PORT } from './ports';

// The two screenshots the install prompt shows (public/manifest.webmanifest), taken by hand on the demo household in
// the day phase: STEWARD_MANIFEST_SHOTS=1 npx playwright test e2e/manifest-shots.spec.ts. It returns at once otherwise.
declare const process: { env: Record<string, string | undefined> };
const SHOTS = [
  ['home-wide', { width: 1280, height: 800 }],
  ['home-narrow', { width: 390, height: 844 }],
] as const;

test('the manifest screenshots: Home in the sample household, in the day', async ({ browser }, testInfo) => {
  test.skip(!process.env.STEWARD_MANIFEST_SHOTS || testInfo.project.name !== 'desktop', 'set STEWARD_MANIFEST_SHOTS=1');
  await restoreVault();
  for (const [name, viewport] of SHOTS) {
    const ctx = await browser.newContext({ viewport, baseURL: `http://localhost:${DEMO_PORT}`, reducedMotion: 'reduce' });
    await ctx.addInitScript(() => { localStorage.setItem('steward-theme', 'light'); });
    const page = await ctx.newPage();
    await loginAs(page, 'alex');
    await page.goto('/');
    await page.getByRole('heading', { level: 1 }).first().waitFor();
    await page.locator('html[data-phase="day"]').waitFor();
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: `public/screenshots/${name}.png` });
    await ctx.close();
  }
});

import AxeBuilder from '@axe-core/playwright';
import { expect, test } from '@playwright/test';
import { loginAs, restoreVault, tab } from './fixtures';

// Simple install spec C9: the service worker gives the installed app a page of its own when Steward can't be reached.
// On the demo household, as alex, who has seen the welcome, so / is Home (the empty household's kit and robin are
// welcome.spec's). The e2e servers run at localhost, so a failed load gets "Steward isn't running"; the asleep page is
// opened directly.
test.beforeAll(async () => { await restoreVault(); });
test.beforeEach(({}, testInfo) => { test.skip(testInfo.project.name !== 'desktop', 'one service worker check is enough'); });

const TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];

test("with Steward out of reach, the installed page says Steward isn't running, and Try again comes back", async ({ page, context }) => {
  await loginAs(page, 'alex');
  await page.goto('/');
  await expect(tab(page, 'Home')).toBeVisible();
  const home = page.url();
  // Registered on load; ready once it is active, its offline files cached at install.
  await page.evaluate(async () => { await navigator.serviceWorker.ready; });

  await context.setOffline(true);
  await page.reload();
  await expect(page.getByRole('heading', { name: "Steward isn't running", level: 1 })).toBeVisible();
  await expect(page).toHaveURL(home);
  const docker = page.getByRole('link', { name: 'Docker Desktop' });
  await expect(docker).toHaveAttribute('href', 'https://www.docker.com/products/docker-desktop/');
  await expect(docker).toHaveAttribute('target', '_blank');
  await expect(docker).toHaveAttribute('rel', 'noopener');

  await context.setOffline(false);
  await page.getByRole('button', { name: 'Try again' }).click();
  await expect(tab(page, 'Home')).toBeVisible();
  await expect(page.getByRole('heading', { name: "Steward isn't running" })).toHaveCount(0);
  // Steward answered, so the asleep page has a time to show.
  expect(Number(await page.evaluate(() => localStorage.getItem('steward-last-seen')))).toBeGreaterThan(0);
});

test('both offline pages have no axe violations, dark and light', async ({ page }) => {
  const found: { page: string; scheme: string; id: string; nodes: string[] }[] = [];
  const pages = [
    ['/offline/not-running.html', "Steward isn't running"],
    ['/offline/asleep.html', "Steward's computer isn't answering"],
  ] as const;
  for (const scheme of ['dark', 'light'] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    for (const [path, heading] of pages) {
      await page.goto(path);
      await expect(page.getByRole('heading', { name: heading, level: 1 })).toBeVisible();
      const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
      found.push(...violations.map((v) => ({ page: path, scheme, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
    }
    // The asleep page with no time leaves the line out, and with one says when, as text.
    await expect(page.getByText(/^This phone last reached it/)).toBeHidden();
    await page.evaluate(() => { localStorage.setItem('steward-last-seen', String(Date.UTC(2026, 10, 20, 18, 5))); });
    await page.reload();
    await expect(page.getByText(/^This phone last reached it .*2026.*\.$/)).toBeVisible();
    const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
    found.push(...violations.map((v) => ({ page: 'asleep, with a time', scheme, id: v.id, nodes: v.nodes.map((n) => n.target.join(' ')) })));
    await page.evaluate(() => { localStorage.removeItem('steward-last-seen'); });
  }
  expect(found).toEqual([]);
});

test("the phone's page says the computer isn't answering, with both causes", async ({ page }) => {
  await page.goto('/offline/asleep.html');
  await expect(page.getByRole('heading', { name: "Steward's computer isn't answering", level: 1 })).toBeVisible();
  await expect(page.getByText('It answers again when that computer is awake, its owner is signed in to it, and Steward is running.')).toBeVisible();
  await expect(page.getByText("Awake for a while and still nothing? Its Tailscale sign-in may have run out. On that computer, open Steward's setup window and look at phone access.")).toBeVisible();
  await expect(page.getByText(/asleep/i)).toHaveCount(0);        // the old answer named one cause only
});

test('the computer page says what to press in Docker Desktop', async ({ page }) => {
  await page.goto('/offline/not-running.html');
  await expect(page.getByRole('heading', { name: "Steward isn't running", level: 1 })).toBeVisible();
  await expect(page.getByText('Open Docker Desktop and wait for it to start, then try again.')).toBeVisible();
  await expect(page.getByText('Still not running? In Docker Desktop, under Containers, press the play button beside steward.')).toBeVisible();
});

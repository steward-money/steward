// Every e2e port in one place. STEWARD_E2E_BASE_PORT moves the whole set (8441-8443 by default; 8471 or 8481 when
// another run holds them). The live gateway on the dev machine holds 8430/8431: never use those.
// Tests must reach the servers of their own run: a hard-coded port talks to whatever else is listening there,
// such as a server left over from an earlier run, with that run's data.
// Read in Node (Playwright and its config); the web tsconfig has no Node types.
declare const process: { env: Record<string, string | undefined> };
const asked = process.env.STEWARD_E2E_BASE_PORT;
const base = Number(asked ?? 8441);
// The set is base..base+6 and base+100..base+103 and base+105; none of them may be 8430 or 8431.
const all = [base, base + 1, base + 2, base + 3, base + 4, base + 5, base + 6, base + 100, base + 101, base + 102, base + 103, base + 105];
if (!Number.isInteger(base) || base < 1024 || base > 65000 || all.some((p) => p === 8430 || p === 8431)) {
  throw new Error(`STEWARD_E2E_BASE_PORT=${asked} is not a usable e2e port (never 8430/8431)`);
}

/** The demo household. */
export const DEMO_PORT = base;
/** The empty households for Set up Steward, one per Playwright project (onboarding ruling 15). */
export const EMPTY_PORT = { phone: base + 1, desktop: base + 2 } as const;
/** The fake gateway beside the demo server (web/e2e/server.sh: the demo port + 100). */
export const GATEWAY_PORT = DEMO_PORT + 100;

/** The demo vault's keeper (web/e2e/vault_keeper.py: the demo port + 102). POST /restore puts the seeded vault back. */
export const VAULT_PORT = DEMO_PORT + 102;

/** The fresh household for the first account's screen: migrated, no people, so /setup has a link to open. */
export const FRESH_PORT = base + 3;
/** The fresh vault's keeper (web/e2e/vault_keeper.py): POST /restore puts it back, POST /setup-link makes a link. */
export const FRESH_KEEPER_PORT = base + 103;

/** The setup window's manager on its fakes (web/e2e/manager_server.py): no Docker, no registry, no network. */
export const MANAGER_PORT = base + 4;

/** An install the setup window made (install-health.spec.ts, ready.spec.ts): the empty household with STEWARD_SETUP_WINDOW=1, no
 *  backup folder, no spare key shown, and a notice from the window that 0.9.0 is out (web/e2e/seed_install_health.py). */
export const INSTALL_PORT = base + 6;

/** Steward at a tailnet name (phone.spec.ts): an empty household whose address is https://steward.tail0e2e.ts.net.
 *  The PC opens it at http://localhost:PHONE_PORT. */
export const PHONE_PORT = base + 5;
/** The stand-in for `tailscale serve` (web/e2e/tailnet_proxy.py): TLS here, forwarding to PHONE_PORT. */
export const PHONE_TLS_PORT = base + 105;
/** The e2e tailnet's name for Steward (never a real one). */
export const TAILNET_HOST = 'steward.tail0e2e.ts.net';

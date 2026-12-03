# Install for your household

## With Docker Desktop

Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and start it. Then paste one line into a terminal.

Copy the line for your computer from [the newest release's notes](https://github.com/steward-money/steward/releases/latest). It is pinned to the exact setup image that release signed.

On Windows: Press Start, type PowerShell, press Enter. Right-click in the window to paste, then press Enter. On Mac or Linux, paste it into a terminal. Mac is not yet tested. On Linux, put `sudo` in front if Docker asks for it.

What the line does, part by part:

| Part | What it does |
|---|---|
| `docker run --rm` | Runs a small launcher once, and removes the launcher when it is done. |
| `--network none` | The launcher has no network. |
| `--read-only`, `--cap-drop ALL`, `--security-opt no-new-privileges` | What the launcher gives up: it can't write to its own files, and has no extra powers. |
| `-v /var/run/docker.sock:/var/run/docker.sock` (`//var/run/docker.sock` in PowerShell) | Lets it make the setup window, which starts and updates Steward. |
| `-e STEWARD_WINDOW_DIGEST=sha256:...` | Names the exact image the setup window is made from. |
| `-e STEWARD_HOST_DOCUMENTS=...` | Where your Documents folder is, so the window can offer a backup folder there. |
| `ghcr.io/steward-money/steward-manager:...@sha256:...` | The exact image, by its digest. |
| `python -m steward_manager launch` | Makes the setup window as its own container, prints its address and ends. The window keeps its notes in the `steward-manager` volume, never your books, and removes only an earlier setup window. |

The line prints an address, `http://127.0.0.1:8425/` with a code on the end. Open it and choose Start. The setup window:

- checks this computer and times a few jobs, to see how Steward will run here;
- starts Steward from images it has checked were built by Steward's release;
- on Windows and Mac, keeps Steward's backups in a `Steward backups` folder in your Documents, once it has checked Steward can write there;
- makes your account's setup link and takes you to it.

Ask can be added later from the window; [the gateway guide](../guides/gateway.md#from-stewards-setup-window) says how.

Reach it from your phone is optional and can be done later from the window; [the access guide](../guides/access.md#phone-access-from-stewards-setup-window) says what it does.

You can close the terminal. The setup window closes itself after 15 minutes with nothing going, and stays in Docker Desktop to be opened again; [the setup window guide](../guides/setup-window.md) says how. Steward keeps running. [S20](../CLAIMS.md#s20) [S27](../CLAIMS.md#s27)

When the window finds an earlier install of Steward on this computer, it doesn't start a second one. It offers to manage that install as it is: its folder, its key and its settings stay the same, and reading is all it does to adopt it. Choose Stop managing it here to go back; the install keeps running. The window also can't see a `./data` folder whose container is gone, so it treats that computer as new.

### If it doesn't start

- `The term 'docker' is not recognized`: Docker Desktop isn't installed, or PowerShell was open before it was. Close PowerShell and open it again.
- `error during connect` or `the docker daemon is not running`: start Docker Desktop and wait until it says it is running, then paste the line again.
- `unknown shorthand flag`: the line was pasted in pieces, or cut at a line break. Paste it again as one line, in PowerShell or Command Prompt.
- `port is already allocated`, naming 8425: another program uses that port. Close it or restart the computer.
- Docker Desktop saying WSL needs an update, or that virtualization is off: its own message says what to do. [Docker's Windows install page](https://docs.docker.com/desktop/setup/install/windows-install/) lists what Windows needs.

On a work network that filters downloads, Steward's setup may not reach ghcr.io. A home network works.

## By hand, on Linux or a NAS

This is the shortest safe path: Steward on your own machine, reached over Tailscale. You need an x86_64 Linux machine with Docker Engine 24 or newer and Docker Compose 2.24 or newer (`docker compose version` shows it), 2 GB of RAM (4 GB more if you add the gateway for Ask) and a Tailscale account. Podman isn't supported yet. arm64 images are built and tested in CI; on arm64 Linux, PDF statements are read as on x86_64 where the kernel can confine the reader, and under Docker Desktop on an ARM computer that depends on Docker's Linux kernel (see [Reading PDFs](../guides/gateway.md#reading-pdfs)). Steward is not yet tested on a Mac.

No Tailscale? Use [On this machine only](../guides/access.md#on-this-machine-only) instead: skip the Tailscale parts of steps 2 and 4, and leave `COMPOSE_PROFILES` out. Every other step stays the same.

1. Get the code and go to the deploy folder.

   ```
   git clone https://github.com/steward-money/steward
   cd steward/deploy
   ```

2. Make your settings file.

   ```
   cp .env.example .env && chmod 600 .env
   ```

   For Tailscale, set `COMPOSE_PROFILES=tailscale` in `.env`, and in your tailnet's admin console turn on MagicDNS and HTTPS certificates.

3. Start Steward. The first start makes the encryption key and empty books in the `steward-data` volume.

   ```
   docker compose up -d
   ```

4. With Tailscale, this shows a sign-in link. Open it to sign this machine in to your tailnet.

   ```
   docker compose logs tailscale
   ```

   Then set `STEWARD_BASE_URL=https://steward.<your tailnet>.ts.net` in `.env`. The tailnet name is on the admin console's DNS page. Run `docker compose up -d` again so Steward picks it up. Prefer an auth key instead? Put one on the `TS_AUTHKEY=` line of `tailscale.env` (copy `tailscale/tailscale.env.example`) before step 3, and there is no link to open.

5. Make the first account's setup link, after the address is final, because passkeys are tied to it.

   ```
   docker compose exec steward steward setup
   ```

   The link works once, for 30 minutes. If it runs out before you open it, run the same command again for a new one. It's safe to run while Steward is up, and it closes the old link.

6. On a phone or computer that can reach the address, open the one-time link that `steward setup` printed, within 30 minutes (or make a new one, as in step 5). Make your account with a name and a username; an email address only if you want email alerts; and a password of at least 12 characters that isn't on the list of common ones. [S19](../CLAIMS.md#s19) There is no open sign-up, so only someone with that link can make the first account. [S7](../CLAIMS.md#s7) Steward may offer to add a passkey for this device. Choose Add a passkey or Not now; you can add one later from the You menu › Sign-in and devices. Then you are signed in. Next time, you sign in on this page.

   <img src="../screenshots/signin.png" width="300" alt="The sign-in page, with fields for username and password.">

7. The first run opens on a welcome. Choose Set up my household. It walks you through Bring in your money, Sort a few and A few extras. Take as much of it as you like now. Choose Later, under the card, to leave the welcome; until you finish it or choose Later, Home brings you back to it.

   <img src="../screenshots/first-run.png" width="300" alt="The welcome the first run opens on, with Set up my household and Look around with a sample household first.">

8. Open the You menu (the button with your name) and choose Settings for &lt;your book's name&gt;, such as Settings for Ours, then Get Steward ready. It lists what is left to set up, such as backups and email.

   <img src="../screenshots/ready.png" width="300" alt="Settings, Get Steward ready, listing what is done and what is left.">

9. Choose Home in the menu.

   <img src="../screenshots/home.png" width="300" alt="Home, with the month so far, bills, the plan and net worth.">

Until you choose a way in, Steward answers only on the machine it runs on, at `http://localhost:8420`. [S13](../CLAIMS.md#s13)

## What you have now

You have a running Steward with your own account.

- After the Docker Desktop path, Steward answers on this computer only, at `http://localhost:8420`, until phone access is turned on. [S13](../CLAIMS.md#s13)
- After the by-hand path, it is reachable over your tailnet or your own network.

Your email address is optional; add it later under Sign-in and devices if you want alerts or an emailed reset link.

Next:

- [Set up email](../guides/email.md) so Steward can send password reset links and invitations.
- [Back up your books](../guides/backups.md) to another disk.
- [Restore on a new computer](../guides/backups.md#restore-on-a-new-computer) from a backup and your spare key.
- [Connect your bank or import files](../guides/bank-data.md).
- [Keep the encryption key safe](../guides/encryption-key.md).
- [Pair the gateway and Ask Claude](../guides/gateway.md), on this machine with compose or on another machine on your tailnet. With a GPU, [speed it up](../guides/gpu.md).
- [If you are locked out](../reference/commands.md#steward-reset-password).

# Open Steward's setup window

Read this when Steward says to do something in its setup window and the window isn't open.

## What it is

Steward's setup window is a small page that runs in Docker on this computer. It can start and stop Steward, update it, keep and restore backups, reset a password, turn on phone access and add Ask. It holds none of your books and none of your keys. [S20](../CLAIMS.md#s20)

## Open it again

1. Open Docker Desktop.
2. Under Containers, press the play button beside steward-manager.
3. Open its Logs and open the address at the bottom.

The address carries a code that changes each time the window starts, so an old address or bookmark stops working. The code is what keeps a web page, or another program, from using the window. Started from a terminal? The address is the last thing it printed. Opening `http://localhost:8425` with no code says these same steps.

## It closes itself

The window closes itself after 15 minutes with nothing going, and stays in Docker Desktop's list. A step that waits on you, such as Tailscale's sign-in, waits 30 minutes after you last used the window. Then phone access turns itself off, and Turn it on again carries on. While the window is stopped, nothing holds Docker's socket. Steward keeps running. [S27](../CLAIMS.md#s27)

An update to Steward updates the window too. The new window is made only from the setup image of a newer release, after its signature is checked, with the same limits as the first window. The old window is removed at the next opening. [S27](../CLAIMS.md#s27)

## If steward-manager isn't in Docker Desktop's list

Paste the line from [the newest release's notes](https://github.com/steward-money/steward/releases/latest) again. Its notes are in the `steward-manager` volume, so it picks up where it was. Nothing of yours changes.

## Without Docker Desktop

On Linux, `docker start -a steward-manager` starts it and prints the address. On a machine with no screen, forward the port from another computer, then open the address it printed there: `ssh -L 8425:127.0.0.1:8425 <the machine>`.

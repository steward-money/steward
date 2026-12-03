# Keep the encryption key safe

Read this before you rely on Steward for anything you cannot re-enter, and again when you change where the key lives.

Your books are encrypted at rest with SQLCipher, using AES-256. [S1](../CLAIMS.md#s1) The key is a 64-character hex string. Without it no book and no backup opens, and Steward cannot recover it for you.

## What the encryption protects

With the key in the same folder as the data, encryption protects copies and backups, not a running box. Someone who can read the whole data folder can read the key beside it. Steward's backups never hold the key, so a backup on another disk or in cloud storage is useless without it. To protect the running machine as well, keep the key on its own mount.

## Keep a copy

Steward calls a saved copy of this key your spare key. On the computer Steward runs on, open Steward at `http://localhost:8420`, go to Settings, then Spare key, and give your password. Steward shows the key once you confirm, and you can save it to a file or print it. You can show it again the same way. Only a manager of the household can, and only on that computer. [S18](../CLAIMS.md#s18) Steward in a Docker container on a server with no screen has no localhost to open, so use the copy-out step below.

1. Find the key. In the `steward-data` volume, copy it out with `docker compose cp steward:/data/steward.key ./steward.key`, then delete the copy once it is in your password manager. With a `./data` folder, it is `data/steward.key`.
2. Save its 64 characters in your password manager, in a note you will recognize.
3. Check the saved copy against the file, character for character.

You enter the spare key in one place: Steward's own first-run page, when you restore on a new computer. It is reached only by the one-time setup link, on that computer, before an account exists. The setup window never asks for it. See [restore on a new computer](backups.md#restore-on-a-new-computer).

This is the one thing a backup cannot give you back. If the machine and your copy are both lost, the books are gone.

## Put the key on its own mount

Use `STEWARD_KEY_FILE` to keep the key outside the data folder, for example as a Docker secret. Backups never hold it. [S2](../CLAIMS.md#s2)

1. For a new install, run `docker compose run --rm steward steward keygen`. It prints a new key and writes nothing. For an install that already has books, move `data/steward.key` instead, because a different key cannot open them.
2. Save the key where `STEWARD_KEY_FILE` will point, such as `/run/secrets/steward_key`.
3. Make the file mode 600 or 400, readable by uid 1000, the user Steward runs as. Steward refuses a key file that other users can read.
4. Set `STEWARD_KEY_FILE` in `.env` and run `docker compose up -d`.

See [commands](../reference/commands.md#steward-keygen) and [configuration](../reference/configuration.md#stewards-settings). For what a copy of the data folder alone gives an attacker, see [the threat model](../explanations/threat-model.md).

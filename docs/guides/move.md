# Move Steward to a new machine

Read this when Steward is changing machines, or you are rebuilding after losing one.

What to carry across is the `data/` folder (or the `steward-data` volume), the key, your settings files and the address.

## Before you start

- Keep the same `STEWARD_BASE_URL`. Passkeys are tied to that address, so keep it and they keep working. If it changes, each person adds their device again.
- Know where the key is. By default it is `data/steward.key`. If `STEWARD_KEY_FILE` keeps it elsewhere, copy that file too. A backup does not hold it (see [the encryption key](encryption-key.md)).

## Move

1. On the old machine, back up and stop.

   ```
   docker compose exec steward steward backup
   docker compose down
   ```

2. Copy the `data/` folder to the new machine, with the key if it lives elsewhere. If you are rebuilding from a backup instead, restore the copies as in [backups](backups.md) before you start Steward, and put the key from your password manager in place.

   A volume install has no folder to copy. On the old machine, make one with `mkdir data && docker compose cp steward:/data/. ./data` while Steward is stopped (`docker compose up --no-start` makes the container if it is gone), and copy that folder across. On the new machine, start on `./data` by setting `STEWARD_DATA_VOLUME=./data` in `.env`.
3. On the new machine, set the owner and the key's mode.

   ```
   sudo chown -R 1000:1000 data
   chmod 600 data/steward.key
   ```

4. Copy `compose.yml`, `.env` and any `proxy.env` and `tailscale.env`. Tailscale signs in again with a new link or auth key, because a new machine joins as a new device. Remove the old device from your tailnet before the new computer signs in: in Tailscale's admin console, under Machines, remove `steward`. Otherwise the new one gets a numbered name, such as `steward-1`, and isn't at the address your phones know. To put that right, remove the old `steward` in the admin console and rename the new device to `steward` there. Steward renames nothing itself. These steps move an install made by hand, which has no setup window; one made with the setup window says the same on its Reach it from your phone step (see [access](access.md)).
5. Point your name at the new machine if you use your own domain (see [access](access.md)).
6. Start Steward, then check the books.

   ```
   docker compose up -d
   docker compose exec steward steward restore-check
   ```

Start Steward only after the data and the key are in place. On an empty data folder it would make a new key and an empty directory, and your books would not open with them. `steward serve` says so in its log when it does.

The gateway's pairing is stored in the same `data/` folder, so it moves with it. If the gateway runs on another machine, it keeps its own pairing.

See [ports and volumes](../reference/ports-and-volumes.md) for everything Steward keeps on disk.

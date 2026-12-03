# Backups and restore

Read this to keep copies of your books, to check that they restore, and to bring one back.

## The backup folder

[The setup window](setup-window.md) keeps Steward's copies in a folder you can open. On Windows and Mac it is `Steward backups` in your Documents, made when you start Steward, once the window has checked that Steward can write there. On Linux the window asks you to choose a folder. To change it later, open the Backups row in the setup window, choose Change and pick another folder. Steward restarts for a moment, and the copies already in the old folder stay there.

Copies are encrypted, and none holds the key, so a copy alone opens nothing. [S2](../CLAIMS.md#s2) That makes a synced folder safe to use: OneDrive can sync it. Keep the copies on this device, not online only (on Windows, Files On-Demand's "Always keep on this device"), because a restore reads them from disk.

Inside Docker means a folder that lives in Docker Desktop's own disk, not one you can open in Explorer. Copies there go when Docker's disk does, so they are no help after a reset. Steward's Home and Get Steward ready say so when the folder is inside Docker. Choose a folder in your Documents or on another drive. [Remove Steward, or reset Docker Desktop](remove.md) says what removes what.

An install the window manages as it is (see [the install guide](../quickstart/install.md)) keeps its own folder, set in its `compose.yml` as the steps below describe.

## The daily backup

Steward backs itself up every day at `STEWARD_BACKUP_AT`, which is `03:00` in your time zone. Each run writes an encrypted copy of the directory and of every book, and keeps the 14 newest of each. Setting `STEWARD_BACKUP_AT=` to an empty value turns it off. You can also change the time in Settings › Get Steward ready, on the Backups row. A new install makes its first copy within a minute of starting, and later copies come at the set time, a missed night once the computer is back.

<img src="../screenshots/backups.png" width="300" alt="The Backups row in Get Steward ready, open, with the time of the daily copy, an Off switch, a ping URL field and the folder the copies go to.">

1. Put the backups on another disk. Uncomment the backups mount in `compose.yml`, pointing at a folder on that disk, and set `STEWARD_BACKUP_DIR=/backups` in `.env`.
2. Optional. Set `STEWARD_BACKUP_PING_URL` to a Healthchecks-style address. Steward fetches it after each good backup, and `<address>/fail` after a bad one, so a missed night alerts you. Keep the address private, because anyone who has it can mark the check up or down.
3. Run `docker compose up -d`. `docker compose logs steward` shows a `Backups:` line that says when the next one runs.

Backups never hold the encryption key, so a backup alone opens nothing. Keep the key somewhere safe (see [the encryption key](encryption-key.md)). [S2](../CLAIMS.md#s2)

## Back up now

```
docker compose exec steward steward backup
```

This writes `steward-directory-YYYYMMDD-HHMMSS.db` and `steward-<slug>-YYYYMMDD-HHMMSS.db` for each book. A book's uploaded files are copied, still encrypted, into `steward-<slug>-files/`. A file removed in the app keeps its copy there for 14 days.

## Check that they restore

```
docker compose exec steward steward restore-check
```

It opens each copy in a scratch folder. Each must open with the key, pass SQLite's integrity check, be at the current schema and hold transactions if its book does, and every uploaded file must decrypt. A backup that holds a link, or a file that isn't a plain copy, fails as damaged, and nothing of it is read. A copy made by a snapshot tool that links unchanged files (rsnapshot, rsync `--link-dest`, Back In Time, Time Machine on HFS+) is refused the same way, with its own line: copy the folder somewhere as plain files and use the copy. It prints one line per book and exits 1 if anything fails. It never prints a key, an amount or a file's name, and it never writes to your live books.

## Restore from Steward's setup window

Open the setup window and the Backups row, and choose Restore last night's copy. Or choose Choose another copy and pick the night you want. Steward stops for a minute, puts back that night's books, and starts again. A restore needs this install's key, changes only the books, and keeps the books it replaced. [S22](../CLAIMS.md#s22)

The books as they were are kept under "Kept from before a restore". Choose Undo straight after a restore, or Put these back later, to bring them back. Choose Remove to delete a kept set for good, which can't be undone. A kept set stays until you remove it, so remove old ones when you are sure. A copy an update made before anyone had an account, when one is left behind, is listed under "Kept from before an update" and can only be removed.

A copy made by another install, or one that doesn't open with this install's key, is refused and nothing changes. To restore onto a new computer, see below.

## Restore on a new computer

Install Steward on the new computer and start it, so the setup window opens. Steward restores on its first run, before anyone has an account.

1. In the setup window, choose Restore from a backup and choose the folder that holds your backups, such as the OneDrive folder the old computer wrote to. Steward reads the folder and can't change anything in it.
2. In the setup window, press Enter your spare key. It opens Steward's own page on its restore screen.
3. Enter your spare key, typed from the printed page or loaded from the saved file. The key goes to Steward's own page, never through the setup window.
4. Steward checks the key against the newest backup on an encrypted copy, which it makes in a check folder in its data folder and removes when the check ends. Nothing else is written until the key opens the whole backup. It says "Your key opens this backup.", restarts once, and puts the books back.
5. Sign in with the account you had.

A wrong key says "That key doesn't open this backup. Nothing changed." and you can try again or choose an earlier backup. A backup that is damaged, missing a book or made by a newer Steward is refused the same way. A snapshot tool's copy with linked files is refused too: copy the folder somewhere as plain files, then choose the copy. Tries are limited to 10 in 15 minutes per address. Behind Docker every browser on this computer reaches Steward from one address, so they share one count. Each step can be cut off: at the next start Steward has either the old books under their key or the fresh install untouched. [S26](../CLAIMS.md#s26)

This computer's empty Steward is replaced, and the page says so. Its key file is replaced with the spare key you entered, and the empty install's own books, which nobody signed in to, are removed instead of kept. An install that has an account is never replaced. Steward makes no backup before the first account exists, not the daily one, not `steward backup` and not the one before an update, so no run of the empty install is in your folder. An update keeps its copy of an empty install in Steward's data folder instead, and removes it when the update is done. [S26](../CLAIMS.md#s26) When the books are back, choose Stop reading it in the setup window, which restarts Steward once and unbinds the folder.

While the folder is chosen, Steward can't start without it. If you move or rename it, or unplug the drive it is on, Steward stays stopped: put the folder back and start Steward, or in the setup window choose This computer, then Restore from a backup, then Stop reading it.

By hand, for an install that has no setup window: mount the folder read-only and set `STEWARD_RESTORE_FROM` to where it is mounted in the container (and `STEWARD_RESTORE_FROM_SHOWN` to its name for the page), restart Steward, run `docker compose exec steward steward setup` for the one-time link, open it, and follow the same page. See [configuration](../reference/configuration.md). `steward restore-new-status` says where it stands ([commands](../reference/commands.md#steward-restore-new-status)). An install whose key file is outside its data folder can't restore this way, with the window or by hand. Put the spare key in its key file and restore it with `steward restore` below.

### A restore that stopped partway

When a restore on a new computer stopped partway and can't finish on its own, Steward doesn't start over the books, and its log says why. Nothing was deleted. The books being put back are in `.restoring` in the data folder, and the empty install's are in `replaced/`.

In the setup window, choose Restore from a backup, then Finish the restore. The window offers it where it says Steward is stopped, and under This computer. It stops Steward, has Steward's own `steward restore --resume` finish a move that was cut off, and starts Steward, which then ends the restore. When no move was cut off it only starts Steward, whose own start finishes the restore. If Steward keeps starting over, the window says "Steward keeps stopping to finish a restore." and offers the same button. Your spare key stays in Steward's data folder the whole time, and the window never reads it. If Steward refuses, it stays stopped and the window shows one line to show someone who can help. Leave both folders as they are.

By hand, for an install that has no setup window: stop Steward and run `docker compose run --rm --no-deps steward steward restore --resume`, then start it again. If that refuses too, leave both folders as they are and ask for help with the line it printed.

## Restore with `steward restore`

For an install you run by hand, stop Steward, restore, and start it again.

```
docker compose stop steward
docker compose run --rm --no-deps steward steward restore
docker compose start steward
```

That puts back the newest whole run: the directory and every book, with their files, from the same night. `--stamp` chooses another run and `--check` says whether it would restore whole, changing nothing. The books it replaces are kept in `replaced/` in the data folder, and `steward restore --kept <id>` puts them back. [S22](../CLAIMS.md#s22) See [commands](../reference/commands.md#steward-restore). It replaces steps 3 to 5 below, and a restore of one book still uses them.

## Restore one book or the directory by hand

Use this when one book is damaged or you are rebuilding. To bring back everything from one night, use `steward restore` above.

1. Stop Steward with `docker compose stop steward`.
2. Pick the copy. The newest has the latest stamp in its name.
3. For a book, copy `steward-<slug>-YYYYMMDD-HHMMSS.db` over `data/books/<slug>/book.db`. For the directory, copy `steward-directory-YYYYMMDD-HHMMSS.db` over `data/directory.db`. The first book, `ours`, is `data/steward.db`.
4. Keep the book's files folder. To bring back one file, copy it from `steward-<slug>-files/<id>` to `data/books/<slug>/files/<id>`. Skip any file ending `.gone`.
5. Make the copies Steward's own with `sudo chown -R 1000:1000 data`.

   With the `steward-data` volume, there is no folder to copy into. With Steward stopped, run each copy as `docker compose run --rm --no-deps --entrypoint cp steward /data/backups/<copy> /data/<target>`, such as `/data/books/<slug>/book.db`. Steward's own user owns the result, so skip the `chown`.
6. Start Steward with `docker compose start steward` and run `steward restore-check`.

Take every copy for one restore from the same run, so the directory and the books agree.

## Restore from an export

An encrypted export made in Settings › Export opens only with the passphrase chosen when it was made, and Steward cannot recover a lost one. It restores as a new book, never over an existing one.

```
docker compose exec steward steward restore-from-export /data/<the export>.steward-backup --name "Restored"
```

Copy the file into the data folder first. The command asks for the passphrase at a prompt. Bank links are not carried over, so link the bank again. See [commands](../reference/commands.md#steward-restore-from-export).

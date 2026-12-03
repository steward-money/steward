# Remove Steward, or reset Docker Desktop

Read this before you reset Docker Desktop, uninstall it, or remove Steward for good.

## Where your books are

On a Docker Desktop install, your books and the key are inside Docker Desktop's own disk, in the `steward_steward-data` volume. They are not in a folder you can see.

These remove them:

- Docker Desktop's Clean / Purge data;
- its reset to factory defaults;
- uninstalling Docker Desktop;
- deleting that volume.

## Before any of these

1. Back up now from [the setup window](setup-window.md).
2. Check the backup folder is outside Docker. Backups inside Docker go when Docker's disk does. [Backups](backups.md) says how to check.
3. Save the spare key, from Settings. A backup can't be opened without it.

## Afterwards

Install again and choose Restore from a backup, with the folder and your spare key. [Restore on a new computer](backups.md#restore-on-a-new-computer) has the steps.

## Remove Steward for good

In Docker Desktop's own screens, in this order:

1. Under Containers, delete the `steward` containers.
2. Under Volumes, delete Steward's volumes.
3. Delete `steward-manager`, then its volume.

This can't be undone without a backup and the spare key.

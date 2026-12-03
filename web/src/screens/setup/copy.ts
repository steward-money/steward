// Release spec 2026-11-05, section 6: the first run's page. Lazy with its screen, so none of it is in the first load.
export const HEADING = 'Your account';
export const YOUR_NAME = 'Your name';
export const EMAIL_LABEL = 'Email (optional)';
export const EMAIL_HINT = 'Only used if you turn on email alerts later.';
export const MAKE_ACCOUNT = 'Create my account';
// The command as docs/quickstart/install.md gives it; the page sets it as code wherever it appears (issue #20).
export const SETUP_COMMAND = 'docker compose exec steward steward setup';
export const NO_LINK = 'Open the link that docker compose exec steward steward setup printed.';
// The server's words (steward/auth/setup_link.py LINK_GONE), for a link this page finds gone before it asks.
// tests/test_setup_link.py keeps the two the same.
export const LINK_GONE = 'This link has expired or was already used. Run docker compose exec steward steward setup again for a new one.';
// The same, when Steward's setup window opened this page: there is no terminal to go back to.
export const LINK_GONE_MANAGED = "This link has expired or was already used. Go back to Steward's setup window and choose Continue for a new one.";
// The passkey is offered only where the address is final (https), never at http://localhost (D20, C12).
export const PASSKEY_HEADING = 'Add a passkey?';
export const PASSKEY_LEDE = 'Next time, sign in with this device instead of your password.';
export const ADD_PASSKEY = 'Add a passkey';
export const NOT_NOW = 'Not now';
export const DIDNT_FINISH = "That didn't finish. Try again.";
// Restore from a backup, in the first run (simple install 3c; claim S26).
export const RESTORE_LINK = 'Restore from a backup';
export const RESTORE_HEADING = 'Restore from a backup';
export const NO_FOLDER_MANAGED = "First choose the folder that holds your backups, in Steward's setup window.";
export const NO_FOLDER_HAND = "Steward isn't pointed at a folder of backups yet.";
export const BACKUPS_GUIDE = 'https://github.com/steward-money/steward/blob/main/docs/guides/backups.md';
export const BACKUPS_GUIDE_LINK = 'Backups guide';
export const NEWEST = 'Backup from {date}, in {folder}.';
export const SPARE_KEY = 'Spare key';
export const SPARE_KEY_HINT = 'Type it from the printed page, or load the saved file.';
export const LOAD_FILE = 'Load the saved file';
export const NOT_A_KEY_FILE = "That isn't the saved spare key file.";
export const RESTORE = 'Restore';
export const EARLIER = 'An earlier backup';
export const KEY_OK = 'Your key opens this backup.';
export const RESTORING = 'Restoring your books. Steward restarts once.';
export const DONE_HEADING = 'Your books are back';
export const DONE = 'Sign in with the account you had.';
export const EMPTY_REPLACED = "This computer's empty Steward was replaced.";
export const SIGN_IN = 'Sign in';
export const STILL_EMPTY = 'This Steward is still empty.';
export const BACK = 'Make a new account instead';
// The server's sentence for each refusal code (services/new_pc_restore.py WORDS); tests/test_setup_link.py keeps them the same.
export const WORDS: Record<string, string> = {
  bad_key: 'A spare key is 64 letters and numbers, in 16 groups of 4.',
  no_folder: "Steward isn't pointed at a folder of backups yet.",
  key_elsewhere: 'This install keeps its key outside its data folder. Restore it by hand: docs/guides/backups.md.',
  has_account: 'Steward is already set up. Sign in.',
  expired: 'That took too long, so nothing was restored. Enter your spare key again.',
  wrong_key: "That key doesn't open this backup. Nothing changed.",
  no_copy: "There's no backup in that folder.",
  incomplete: "This backup is missing a book, so it can't be restored whole. Nothing changed.",
  damaged: 'This backup is damaged. Nothing changed.',
  linked: 'This backup holds linked files, and Steward reads only plain copies. Nothing changed. Copy the folder somewhere as plain files, then choose the copy.',
  newer: 'This backup was made by a newer Steward. Update Steward, then restore.',
  disk: "There isn't enough free space to restore this backup. Nothing changed.",
  folder_gone: 'The folder of backups is no longer there, so nothing was restored. Choose it again, then enter your spare key.',
  stuck: 'The restore stopped partway and cannot finish on its own. Nothing was deleted. Follow "A restore that stopped partway" in docs/guides/backups.md.',
  unfinished: "The restore didn't finish this time. Nothing was deleted. Steward tries again when it next starts.",
};
export const COULDNT = "The restore couldn't run. Nothing changed.";
export const LOST = 'Steward has no restore waiting, so nothing was restored. Enter your spare key again.';
// Steward stayed down after the key was taken. The first sentence is the setup window's own (manager/copy.ts
// STOPPED_TO_RESTORE; Restore.test.tsx keeps them the same); the second says where it is finished.
export const STOPPED_TO_RESTORE = "Steward stopped to restore and hasn't started again.";
export const STOPPED_MANAGED = 'Go back to the setup window to finish the restore.';
export const STOPPED_HAND = 'Follow "A restore that stopped partway" in docs/guides/backups.md.';
export const CHECK_AGAIN = 'Check again';
// The books a backup lists but doesn't hold (services/new_pc_restore.py without_line).
export const without = (n: number) => (n === 1
  ? "1 archived book or Sample came back without its file, since the backup lists it but doesn't hold it."
  : `${n} archived books and Samples came back without their files, since the backup lists them but doesn't hold them.`);

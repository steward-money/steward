// Your spare key: the same words in the first run and in Settings (simple install spec 8.3, S18).
export const TITLE = 'Your spare key';
export const LEDE = 'Steward locks your books, and only this computer holds the key. A spare is what opens a backup if this computer is ever lost.';
export const SAVE = 'Save my spare key';
export const SAVE_LINE = 'To a file, or print it. Keep it somewhere safe, away from this computer.';
export const ASKS_FIRST = "We'll ask for your password first.";
export const LATER = 'Later, in Settings';
export const SHEET_TITLE = 'Show your spare key?';
export const SHEET_LINE = 'Anyone with your spare key and a backup can open your books.';
export const YOUR_PASSWORD = 'Your password';
export const SHOW_KEY = 'Show my spare key';
export const SAVE_FILE = 'Save to a file';
export const PRINT = 'Print';
export const DONE = 'Done';
export const CONTINUE = 'Continue';
export const PRINT_HEADING = 'Steward spare key';
export const COPY_OF = "A copy of Steward's encryption key.";
export const KEY_LABEL = 'Your spare key, in groups of four';
export const DIDNT_FINISH = "That didn't finish. Try again.";
/** The server's words (api/spare_key.py NOT_HERE); tests/test_spare_key.py keeps the two in step. */
export const NOT_HERE = 'Save your spare key on the computer Steward runs on, at http://localhost:8420.';
export const shownLine = (when: string): string => `Last shown ${when}.`;

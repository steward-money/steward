import type { AskError, ErrorCode, Missing, ModelError, PhoneError, UpdateError } from './api';

export const NO_TOKEN = "Open Steward's setup window";
export const REOPEN_STEPS = ['Open Docker Desktop.', 'Under Containers, press the play button beside steward-manager.',
  'Open its Logs and open the address at the bottom.'] as const;      // "Docker Desktop" links NO_DOCKER_LINK_HREF
export const REOPEN_WHY = 'The address carries a code that changes each time the window starts.';
export const REOPEN_TERMINAL = 'Started from a terminal? The address is the last thing it printed.';
export const REOPEN_GONE_BEFORE = 'No steward-manager in the list? Paste the line from ';
export const REOPEN_GONE_LINK = "Steward's release notes";
export const RELEASES = 'https://github.com/steward-money/steward/releases/latest';
export const REOPEN_GONE_AFTER = ' again. Nothing of yours changes.';
export const CLOSED = "Steward's setup window is closed";
export const CLOSED_LINE = 'It closes itself after 15 minutes with nothing going. Steward keeps running.';
// After an update the window made its successor and stepped aside (src/steward_manager/window.py). It answers for two
// more minutes, and until then port 8425 is still its own: Docker refuses to start the new one with those words.
export const WINDOW_REPLACED = "This setup window updated too, and closes in two minutes, or when whatever is still going here ends. After that, press the play button beside steward-manager in Docker Desktop to open the new one. If Docker says port 8425 is already allocated, this one hasn't closed yet, so wait a moment and press play again.";
// A change asked of a window that has stepped aside (409 busy, who "window"): it starts no new run.
export const WINDOW_CLOSING = 'This setup window updated and is closing, so it starts nothing new. In Docker Desktop, press the play button beside steward-manager to open the new one.';
export const INSIDE_DOCKER = 'Steward keeps your books inside Docker Desktop. Resetting or removing Docker Desktop removes them. Your backups and your spare key are what bring them back.';
export const REMOVE_GUIDE_LINK = 'Before you reset or remove Docker Desktop';
export const REMOVE_GUIDE = 'https://github.com/steward-money/steward/blob/main/docs/guides/remove.md';
export const ONE_USER = 'Steward runs while you are signed in to this computer. Other people in your household reach it from their phones, not from their own Windows account.';
export const NO_DOCKER = "Steward can't reach Docker";
export const NO_DOCKER_LINE_BEFORE = 'Make sure ';
export const NO_DOCKER_LINK = 'Docker Desktop';
export const NO_DOCKER_LINK_HREF = 'https://www.docker.com/products/docker-desktop/';
export const NO_DOCKER_LINE_AFTER = ' is running, then paste the command again.';
export const REFUSED = 'Steward is already on this computer';
export const REFUSED_LINE = "Steward found an earlier install here. It won't start a new, empty one beside it, so nothing of yours changes.";
export const REFUSED_OPEN = 'Open it as you did before, at http://localhost:8420.';
export const LOADING = 'Looking at this computer';

export const BEFORE = 'Before you start';
export const OVERVIEW = "Here's what happens";
export const ABOUT = 'All on this computer.';
export const SMALL_BEFORE = 'Steward runs here, not in the cloud. Phone access uses ';
export const TAILSCALE = 'Tailscale';
export const TAILSCALE_HREF = 'https://tailscale.com';
export const SMALL_AFTER = ', free for personal use. Stop or skip at any point.';
export const START = 'Start';
export const STEP_DOWNLOAD = 'Download Steward';
export const STEP_CHECK = 'Check this computer';
export const STEP_ACCOUNT = 'Create your account';
export const STEP_KEY = 'Save your spare key';
export const STEP_PHONE = 'Reach it from your phone';
export const STEP_LOOK = 'Look around';
export const PILL_PHONE = 'Optional';
export const PILL_LOOK = 'Your pace';

/** A size in decimal units: `130 MB`, or `1.2 GB` from a gigabyte up. */
export function sizeLabel(bytes: number): string {
  return bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.round(bytes / 1e6)} MB`;
}

export const STARTING = 'Starting Steward';
/** While the download runs: `Downloading, 40 of 130 MB` (both in the total's unit), or plain `Downloading` before the size is known. */
export function downloading(done: number, total: number): string {
  if (total <= 0) return 'Downloading';
  const part = total >= 1e9 ? (done / 1e9).toFixed(1) : String(Math.round(done / 1e6));
  return `Downloading, ${part} of ${sizeLabel(total)}`;
}
/** Once downloaded: `Downloaded, 130 MB`, or plain `Downloaded` when an earlier start downloaded it and this one has no size. */
export const downloaded = (total: number) => (total > 0 ? `Downloaded, ${sizeLabel(total)}` : 'Downloaded');
export const CHECKING = 'Checking the signature';
export const CHECKED = "Checked: signed by Steward's release build";
export const STARTING_UP = 'Starting up';
export const STARTED = 'Started';
export const FIRST_TIME = 'Takes about a minute the first time.';
export const STOP = 'Stop Steward';
export const STOPPED = 'Steward is stopped.';
export const START_AGAIN = 'Start again';
export const TRY_AGAIN = 'Try again';
export const WHAT_STEWARD_SAID = 'What Steward said';

export const ERRORS: Record<Exclude<ErrorCode, 'existing'>, string> = {
  no_release: "This copy of Steward's setup isn't from a release, so it won't download anything.",
  no_docker: "Steward can't reach Docker.",
  offline: "Steward couldn't reach ghcr.io, where it downloads from. Check this computer's connection. A work network that filters downloads can block it; a home one works.",
  disk_full: 'This computer ran out of disk space during the download. Free some space, then try again.',
  not_signed: "The download didn't match Steward's release signature, so it was removed and nothing was started.",
  unchecked: "Steward couldn't check the download's signature just now, so it was removed and nothing was started. Check this computer's connection, then try again.",
  port_taken: 'Something else on this computer is using port 8420, which Steward answers on. Close that program, or restart the computer, then try again.',
  no_answer: "Steward didn't answer within three minutes.",
  compose: "Docker couldn't start Steward.",
};

export const THIS_COMPUTER = 'This computer';
export const TIMING = 'Timing a few small jobs';
export const IS_LAPTOP = 'Is this a laptop?';
export const YES = 'Yes';
export const NO = 'No';
export const CONTINUE = 'Continue';
export const CHECK_AGAIN = 'Check again';
export const OPENED = 'Opened in your browser.';
export const OPEN_BY_HAND = 'If nothing opened, open your account page.';
export const ALREADY = 'Steward already has an account.';
export const OPEN_STEWARD = 'Open Steward';
export const STEWARD_URL = 'http://localhost:8420';
export const BAD_ANSWER = "Steward's answer couldn't be used. Try Continue again.";
export const HERE = 'On this computer';
export const INSTALLED = 'Steward';
/** When the install on this computer and this window come from different releases; tags show without their `v`. */
export const otherRelease = (installed: string, window: string) =>
  `Steward ${installed.replace(/^v/, '')} is installed. This window is from ${window.replace(/^v/, '')}.`;
export const RUNNING = 'Steward is running.';
export const CHECK_THIS = 'Check this computer';

export const BACKUPS = 'Backups';
export const RESET = 'Reset a password';
export const NEEDS_UPDATE = "This install's version doesn't have these buttons yet. Updating it brings them.";
export const CHECK_UPDATES = 'Check for new versions';
export const CHECK_LINE_BEFORE = 'Once a day, ask ';
export const CHECK_LINE_LINK = 'ghcr.io';
export const CHECK_LINE_LINK_HREF = 'https://github.com/features/packages';
export const CHECK_LINE_AFTER = ' whether a newer Steward is out. Nothing about you or this computer is sent.';

export const updateOut = (v: string) => `Steward ${v} is out.`;
export const WHATS_NEW = "What's new";
export const UPDATE = 'Update';
export const UPDATE_BY_HAND = 'How to update this install';
export const UPDATE_BY_HAND_HREF = 'https://github.com/steward-money/steward/blob/main/docs/guides/upgrade.md';

export const UPDATING = 'Updating Steward';
export const KEEP_OPEN = 'Keep this window open until it finishes.';
export const BACKING_UP = 'Backing up your books';
export const BACKED_UP = 'Backed up your books';
export const MOVING = 'Moving your books to the new version';
export const ROLLING_BACK = 'Putting everything back';
export const PRUNED = "Removed the previous version's images.";
export const STARTS_WITH_DOCKER_BEFORE = 'Steward runs while ';
export const STARTS_WITH_DOCKER_LINK = 'Docker Desktop';
export const STARTS_WITH_DOCKER_HREF = 'https://docs.docker.com/desktop/settings-and-maintenance/settings/';
export const STARTS_WITH_DOCKER_AFTER = ' does. To start it with your computer, turn on Start Docker Desktop when you sign in to your computer, in its Settings, under General.';
export const STARTS_WITH_DOCKER = STARTS_WITH_DOCKER_BEFORE + STARTS_WITH_DOCKER_LINK + STARTS_WITH_DOCKER_AFTER;
export const startedVersion = (v: string) => `Started Steward ${v}`;
export const NEXT_TIME = 'Next time, start setup with this line:';
export const COPY_LINE = 'Copy the line';
export const BACK_TO_STEWARD = 'Back to Steward';

export const UPDATE_ERRORS: Record<UpdateError, string> = {
  not_current: 'This install updates by hand.',
  unhealthy_before: "Steward isn't answering, so it wasn't updated.",
  offline: "Steward couldn't reach ghcr.io. Nothing changed.",
  unchecked: "Steward couldn't check the new version's signature just now, so nothing changed. Try again later.",
  disk_full: 'This computer ran out of disk space during the download. Nothing changed.',
  not_signed: "The new version didn't match Steward's release signature, so nothing changed. If this setup window is many months old, paste the newest line from Steward's release notes and try again.",   // "Steward's release notes" links RELEASES
  download: "The download didn't finish. Nothing changed.",
  unsafe_project: "The new version's settings didn't pass Steward's checks, so nothing changed.",
  backup: "Steward couldn't back up your books first, so it wasn't updated.",
  skipped: "One book couldn't be backed up, so Steward wasn't updated.",
  compose: '', no_answer: '', restore: '',        // these three end in rolled_back or stuck, said below
};
/** An update's error as words: the release notes link sits on its words in a signature that didn't match. */
export const NOT_SIGNED_LINK = REOPEN_GONE_LINK;
export const rolledBack = (v: string) => `The update didn't work, so Steward is back on ${v} with your books as they were.`;
export const STUCK = "Steward couldn't put everything back by itself. Your books from before the update are in the backup folder.";

export const folderLine = (path: string) => `Copies go to ${path}.`;
export const ENCRYPTED = 'Copies are encrypted, and none holds the key.';
export const ONEDRIVE_OK = 'OneDrive can sync this folder.';
export const INSIDE = 'Copies are kept inside Docker for now.';
export const CHOOSE_FOLDER = 'Choose a folder';
export const SAME_COMPUTER = 'This folder is on this computer. Keep a copy somewhere else too.';
export const SYNCED = /onedrive|dropbox|google drive|icloud/i;      // the same words as Steward's install_health.SYNCED
export const backupsTo = (path: string) => `Backups go to ${path}.`;
export const CHANGE = 'Change';
export const FOLDER = 'Folder';
export const USE_FOLDER = 'Use this folder';
export const RESTARTS = 'Steward restarts for a moment.';
export const OLD_STAY = 'Copies already in the old folder stay there.';
export const ADOPTED_FOLDER = "This install's compose file decides where copies go.";
export const ADOPTED_FOLDER_LINK = 'How to change it';
export const ADOPTED_FOLDER_HREF = 'https://github.com/steward-money/steward/blob/main/docs/guides/backups.md';
export const FOLDER_FALLBACK = "Steward couldn't use that folder.";
export const FOLDER_ERRORS = {
  relative: 'Use the whole path, starting with C:\\ or /.', unc: "Choose a folder on this computer's own drive.",
  system: 'Choose a folder of your own, such as one in Documents.',
  root_home: "A folder in the root user's home can't be used. Choose a folder of your own, such as one in Documents.",
  data: "That's where Steward keeps its books. Choose another folder.",
  chars: "Folder names can't end in a space or a dot, or hold \" * ? < > |.", long: 'Choose a shorter path.',
  not_shared: 'Choose a folder in your home folder, so Docker can reach it.',
  window: "Steward's setup window keeps its own files at /state, so a folder there can't be used. Choose another folder.",
  // Windows on Hyper-V with the line pasted into Command Prompt: nothing says what kind of computer this is, so only a
  // folder on a drive Docker really has is used. Also what a start says when it stopped binding a folder recorded before.
  unproven: "The line was pasted into Command Prompt, so Steward can't tell where this computer's folders are. Paste the line into PowerShell instead, or choose a folder on a drive this computer has, such as one that starts with C:\\.",
  unreachable: "Docker can't reach that folder.", unwritable: "Steward can't write to that folder.",
  command_prompt: "The line was pasted into Command Prompt, which couldn't say where your Documents folder is.",
  no_documents: "The line didn't say where your Documents folder is.",
  linux: '',                                                 // INSIDE alone
} as const;

export const CHOOSE_ANOTHER = 'Choose another copy';
export const RESTORE = 'Restore';
export const confirmRestore = (when: string) =>
  `Steward stops for a minute and puts back your books from ${when}. Your books as they are now are kept, so you can undo this.`;
export const RESTORING = 'Putting back your books';
export const restored = (when: string) => `Put back your books from ${when}.`;
export const UNDO = 'Undo';
export const JUST_BEFORE = 'just before the restore';
export const KEPT = 'Kept from before a restore';
export const KEPT_UPDATE = 'Kept from before an update';
export const keptLine = (when: string) => `Your books as they were ${when}`;
export const PUT_BACK = 'Put these back';
export const REMOVE = 'Remove';
export const REMOVE_CONFIRM = "Remove these for good? This can't be undone.";
export const REMOVED_KEPT = 'Removed your books from {when}.';
// An update's copy of an install nobody had an account in yet (Backups, under KEPT_UPDATE): only ever removed.
export const copyLine = (when: string) => `A copy an update made ${when}, before anyone had an account`;
export const removeCopy = (when: string) => `Remove the copy from ${when}`;
export const REMOVE_COPY_CONFIRM = "Remove it for good? This can't be undone.";
export const REMOVED_COPY = 'Removed the copy from {when}.';
export const RESTORE_FAILED = "The restore didn't finish.";
export const RESTORE_NO_ANSWER = "Steward didn't answer after the restore.";
// A restore cut off that no runner can finish here: the window forgets it, and Steward itself says what is left.
export const RESTORE_CANT_FINISH = "The restore didn't finish, and this window can't finish it. Run steward restore --resume to finish it.";
export const RESTORE_REFUSED: Record<string, string> = {
  no_copy: 'There are no copies in this folder yet.', incomplete: "This night's copies aren't all there, so nothing changed.",
  wrong_key: "These copies don't open with this install's key, so nothing changed.", damaged: 'A copy is damaged, so nothing changed.',
  linked: 'These copies hold linked files, and Steward reads only plain copies, so nothing changed. Copy the folder somewhere as plain files, then choose the copy.',
  newer: 'A newer Steward made these copies, so nothing changed.', disk: "There isn't room on this computer to put them back.",
  running: "Steward didn't stop, so nothing changed.", interrupted: 'Finishing a restore that was cut off.',
};

export const ADOPT_LINE = 'You can manage it from here as it is. Its folder, its key and its settings stay the same.';
export const dataAt = (shown: string) => `Its books are in ${shown}.`;
export const ADOPT = 'Manage it here';
export const LEAVE = 'Leave it alone';
export const ADOPT_NONE_RUNNING = 'Start it the way you did before, then open this window again.';
export const ADOPT_SEVERAL = "Steward found more than one install, so it won't choose between them.";
export const ADOPT_FAILED = "Steward couldn't take that install on. Nothing changed.";
export const MANAGED_HERE = 'Managed here as it is.';
export const STOP_MANAGING = 'Stop managing it here';
export const STOPPED_MANAGING = 'This window no longer manages it. Nothing about it changed.';

export const WHOSE = 'Whose password';
export const NEW_PASSWORD = 'New password';
export const NEW_PASSWORD_AGAIN = 'New password again';
export const SIGNS_OUT = 'This signs them out everywhere and removes their passkeys.';
export const RESET_BUTTON = 'Reset password';
export const confirmReset = (name: string) => `Reset ${name}'s password? This can't be undone.`;
export const resetDone = (name: string) => `${name} can sign in with the new password.`;
export const NO_USER = 'That person is no longer in the household.';
export const RESET_FAILED = "Steward couldn't reset that password. Nothing changed.";
export const NO_HOUSEHOLD = "Steward couldn't say who is in the household.";

export const PHONE = 'Reach it from your phone';
export const PHONE_LEAD = 'Steward uses Tailscale, a free private network for your own devices.';   // Tailscale links to TAILSCALE_HREF
export const RESTART_LINE = 'Steward restarts once to take its new address. This computer keeps opening it at http://localhost:8420.';
export const TURN_ON = 'Turn on phone access';
export const NOT_NOW = 'Not now';
export const BACK = 'Back';
export const DONE = 'Done';
export const AFTER_ACCOUNT = 'Make your account in your browser first, then come back here.';
export const STARTING_TS = 'Starting Tailscale';
export const SIGN_IN = 'Sign in to Tailscale';
export const SIGN_IN_LINE = 'It opens in a new tab. Sign in or make a free account there, then come back.';
export const signedInAs = (tailnet: string) => `Signed in to Tailscale as ${tailnet}`;
export const ADMIN_DNS = 'https://login.tailscale.com/admin/dns';
export const ADMIN_MACHINES = 'https://login.tailscale.com/admin/machines';
export const ADMIN_CONSOLE = 'admin console';
/** Each missing setting as words around the link to the admin page that fixes it: `before`, the link's words, `after`. */
export const MISSING: Record<Missing, [string, string, string]> = {
  magic_dns: ["Turn on MagicDNS in Tailscale's ", ADMIN_CONSOLE, '.'],
  https: ["Turn on HTTPS Certificates in Tailscale's ", ADMIN_CONSOLE, '.'],
  approval: ["Approve this device in Tailscale's ", ADMIN_CONSOLE, '.'],
};
export const MISSING_HREF: Record<Missing, string> = { magic_dns: ADMIN_DNS, https: ADMIN_DNS, approval: ADMIN_MACHINES };
export const MOVING_ADDRESS = 'Moving Steward to its new address';
export const ON_NETWORK = 'Steward is on your network';
export const TURNING_OFF = 'Turning phone access off';
export const SCAN = 'Scan with your phone';
export const ADDRESS_QR = "QR code for Steward's address";
export const ON_PHONE = 'On your phone';
export const ON_PHONE_LINE = 'Install Tailscale and sign in with the same account, then scan the code. After you sign in, Steward offers a passkey.';
export const FIRST_VISIT = "The first visit can take half a minute while Tailscale makes Steward's certificate.";
export const LAPTOP_PHONE = 'This is a laptop, so Steward sleeps when it does. Your phone reaches it while the laptop is awake, and bank syncs catch up when it wakes.';
export const TURN_OFF = 'Turn phone access off';
export const OFF_CONFIRM = 'Turn phone access off?';
export const OFF_BODY = "Phones, and anyone you invited, can't reach Steward until it's on again. Steward restarts once.";
export const KEEP_ON = 'Keep it on';
export const OFF_SHORT = 'Phone access is off. Steward is at http://localhost:8420 only.';     // turned off while it waited on a sign-in
export const OFF_LINE = `${OFF_SHORT} Its place on your Tailscale network is kept, so turning it on again needs no sign-in.`;
export const TURN_ON_AGAIN = 'Turn it on again';
export const REMOVE_FROM_TS_BEFORE = 'To remove it from Tailscale, use the ';
export const SHOW_CODE = 'Show the code';
export const renamed = (name: string) => `Steward's name on your Tailscale network is now ${name}.`;
export const RENAMED_LINE = 'Passkeys made at the old address stop working. Move Steward to the new name?';
export const MOVE = 'Move it';
export const nameTaken = (name: string) => `Another device on your Tailscale network is already called steward, so this one is ${name}. It is probably your old computer.`;
export const NAME_TAKEN_FIX_BEFORE = 'To keep the address your phones know: in ';       // then ADMIN_CONSOLE -> ADMIN_MACHINES
export const NAME_TAKEN_FIX_AFTER = ', remove the old steward, then rename this one to steward. Then check again.';
export const useName = (name: string) => `Use ${name} instead`;
export const USE_NAME_LINE = 'Passkeys made at the old address stop working, and anyone you invited needs a new invite.';
export const signsOut = (day: string) => `Tailscale signs this computer out on ${day}. So phones keep working, turn off key expiry for steward in `;   // then ADMIN_CONSOLE -> ADMIN_MACHINES, then '.'
export const PHONE_ERRORS: Record<PhoneError, string> = {
  not_own: "This install's way in is set in its own files.",
  offline: "Docker couldn't download Tailscale. Check this computer's connection.",
  disk_full: 'This computer ran out of disk space downloading Tailscale. Free some space, then try again.',
  compose: "Docker couldn't start Tailscale.", no_status: "Tailscale didn't start.",
  no_answer: "Steward didn't answer at its new address, so it's back at http://localhost:8420.",
  // The run waited on the person (a sign-in, a setting, the taken name) for 30 minutes with the window unused.
  waited: 'Phone access waited 30 minutes with this window unused, then turned itself off. Nothing else changed.',
};

// Ask on this computer.
export const ASK = 'Ask';
export const ASK_LEAD = 'Ask answers questions about your money with Claude. A gateway on this computer hides names before anything is sent.';
export const ASK_TAKES = 'What it takes';
export const ASK_COST = "About 2 cents a question at Claude's prices, with a $10 a month cap you can change.";
export const ASK_DOWNLOADS = 'Two downloads: the gateway, then its name check, about 1.5 GB.';
export const ASK_MEMORY = '6 GB of memory for Docker.';
export const ASK_KEY_NEEDED = 'A Claude API key from Anthropic.';                 // "Anthropic" links to ANTHROPIC_KEYS
export const ANTHROPIC_KEYS = 'https://console.anthropic.com/settings/keys';
export const ASK_RESTART = 'Steward restarts once to find its gateway.';
export const ADD_ASK = 'Add Ask';
export const GW_DOWNLOADING = 'Downloading the gateway';
/** While the gateway downloads: `Downloading the gateway, 40 of 130 MB`, or plain before the size is known. */
export const gwDownloading = (done: number, total: number) => downloading(done, total).replace(/^Downloading/, GW_DOWNLOADING);
export const gwDownloaded = (size: string) => `Downloaded the gateway, ${size}`;
export const GW_DOWNLOADED = 'Downloaded the gateway';                            // when an earlier run downloaded it and this one has no size
export const GW_STARTING = 'Starting the gateway';
export const GW_STARTED = 'The gateway is running';
export const NAMES_GETTING = 'Getting the name check ready. This download happens once.';
export const NAMES_READY = 'The name check is ready';
export const KEY_LABEL = 'Claude API key';
export const KEY_HELP = 'Paste it here. It goes straight to the gateway on this computer. Steward and this window keep no copy.';
export const SHOW_KEY = 'Show the key';
export const KEY_SHOWS = 'Your key shows as you type.';             // where the browser can't mask the field
export const KEY_TEST = 'Saving it sends one empty request to Anthropic to check the key.';
export const SAVE_KEY = 'Save the key';
export const KEY_SAVED = 'The Claude key works';
export const KEY_UNCHECKED = "Saved. Anthropic didn't answer just now, so the key isn't checked yet.";
export const KEY_NEW = "New to Anthropic's API? Make a Console account and add credits before you make a key.";
export const ANTHROPIC_BILLING = 'https://console.anthropic.com/settings/billing';      // "add credits" and "Add some" link here
export const KEY_BILLING = 'Saved. Anthropic says this account has no credits yet. Add some, then Ask can answer.';
export const KEY_CAP_SPENT = "Saved. This month's cap is spent, so the key isn't checked yet.";
export const KEY_CONFIG = "Saved. The gateway's settings couldn't be read, so the key isn't checked yet.";
export const KEY_ERRORS = {
  bad_key: "That doesn't look like a Claude API key.", refused: "Anthropic refused that key, so it wasn't kept.",
  not_ready: "The gateway isn't ready for a key yet.", failed: "The gateway couldn't save the key.",
  refused_kept: "Anthropic refused that key, and the gateway couldn't remove it. Paste a key that works, or remove it.",
  refused_held: 'Anthropic refuses the key the gateway holds. Paste a key that works, or remove it.',
  unsure: "The gateway's answer was cut off, so it isn't known whether it took this key. Paste it again.",
};
export const CODE_HEAD = 'Type this code in Steward';
export const CODE_WHERE = 'In Steward, open Settings, then Get Steward ready, and type it under Ask.';
export const codeLeft = (minutes: number) => `It works for ${minutes} more minute${minutes === 1 ? '' : 's'}.`;
export const GET_CODE = 'Show the code';
export const NEW_CODE = 'Get a new code';
export const CODE_GONE = 'That code stopped working.';
export const PAIRED = 'Paired with Steward';
export const ASK_ON = 'Ask is on.';
export const ASK_NOT_READY = "Ask isn't ready yet.";                   // Installed, once turned on and before it is paired
export const OPEN_ASK = 'Open Ask';
export const CHAT_NEXT = "In Steward, turn on chat for your book under Settings, then Chat. It shows what Claude will and won't see first.";
export const TURN_OFF_ASK = 'Turn Ask off';
export const OFF_ASK_Q = 'Turn Ask off?';
export const OFF_ASK_BODY = 'The gateway stops and Steward restarts once. The Claude key, the pairing and any model stay on this computer, so turning Ask on again needs no key or code. It downloads the gateway again only after an update, or if Docker removed it.';
export const KEEP_ASK = 'Keep it on';
export const TURNING_OFF_ASK = 'Turning Ask off';
export const ASK_OFF_LINE = 'Ask is off. The Claude key, the pairing and any model are kept on this computer.';
export const ASK_ON_AGAIN = 'Turn it on again';
export const REMOVE_KEY = 'Remove the Claude key';
export const REMOVE_KEY_Q = 'Remove the Claude key?';
export const REMOVE_KEY_BODY = "Ask stops answering until you paste a key again. This can't be undone here. To retire the key itself, delete it at Anthropic.";
export const KEY_REMOVED = 'The Claude key is removed from this computer.';
export const KEY_NOT_REMOVED = "The gateway couldn't remove the key.";
export const ASK_MODEL = 'A model on this computer';                                // opens the model screen
export const ASK_ADOPTED = "This install's gateway is set in its own files.";
export const GATEWAY_GUIDE = 'https://github.com/steward-money/steward/blob/main/docs/guides/gateway.md';   // shown beside ASK_ADOPTED as GATEWAY_GUIDE_LINK
export const GATEWAY_GUIDE_LINK = 'The gateway guide';
// Any change the manager refuses because another is still going (409 busy). The answer names what holds it, in one
// of the manager's fixed words (src/steward_manager/runs.py's Who); a word this window has no line for gets BUSY.
export const BUSY = 'Steward is in the middle of something else. Try again when it finishes.';
export const BUSY_WHO: Record<string, string> = {
  start: 'Steward is starting or stopping.', adopt: 'The install is being taken on here.',
  backups: 'The backup folder is changing.', restore_folder: 'Steward is being pointed at your backups.', update: 'An update is running.', restore: 'A restore is running.',
  phone: 'Phone access is changing.', ask: 'Ask is turning on or off.', models: 'The local model is changing.',
};
const TRY_WHEN_DONE = "Try again when it's done.";
/** The busy line for a change the manager refused, naming what holds it when the answer says. */
export const busyLine = (who?: string | null) =>
  who === 'window' ? WINDOW_CLOSING : who && who in BUSY_WHO ? `${BUSY_WHO[who]} ${TRY_WHEN_DONE}` : BUSY;
// An update or a restore that was cut off, or that a window was closed in, waits to be finished while nothing runs
// (409 unfinished). Every change but its own resume and Stop is refused; the line has one button, which finishes it.
export const UNFINISHED_WHO: Record<string, string> = { update: "An update didn't finish.", restore: "A restore didn't finish." };
export const FINISH_WHO: Record<string, string> = { update: 'Finish the update', restore: 'Finish the restore' };
/** The line for a change refused because an update or a restore waits to be finished. */
export const unfinishedLine = (who?: string | null) => (who && who in UNFINISHED_WHO ? UNFINISHED_WHO[who]! : BUSY);
/** Phone access, signed in, waiting for another change to finish (or to be finished) before it moves Steward. */
export const phoneWaiting = (who?: string | null, unfinished?: string | null) =>
  !who && unfinished && unfinished in UNFINISHED_WHO ? `${UNFINISHED_WHO[unfinished]} Phone access carries on once it's finished.`
    : `${who && who in BUSY_WHO ? BUSY_WHO[who] : 'Steward is in the middle of something else.'} Phone access carries on when it's done.`;
export const dockerHas = (have: string) => `Docker has ${have} GB here; Ask needs 6.`;
export const MEMORY_NEXT = {
  windows: 'Docker gets half of this computer\'s memory unless that was changed, so a computer with less than 12 GB can\'t run Ask. With more, raise it in WSL Settings, under Memory and processor.',
  mac: "Raise it in Docker Desktop's Settings, under Resources.",
  linux: "This computer doesn't have the memory for Ask." } as const;
export const WSL_SETTINGS = 'https://learn.microsoft.com/windows/wsl/wsl-config';       // "WSL Settings" links here
export const ASK_ERRORS: Record<AskError, string> = {
  not_own: ASK_ADOPTED, needs_memory: 'Ask needs 6 GB of memory for Docker.',
  offline: "Docker couldn't download the gateway. Check this computer's connection.",
  disk_full: 'This computer ran out of disk space downloading the gateway. Free some space, then try again.',
  not_signed: "The gateway's download wasn't signed by Steward's release build, so it was removed.",
  unchecked: "Steward couldn't check the gateway's signature just now, so it was removed and nothing was started. Check this computer's connection, then try again.",
  compose: "Docker couldn't start the gateway.", no_answer: "Steward didn't answer after the change, so Ask is off again.",
  busy: BUSY,
};

// A local model (screens/AskModel.tsx).
export const MODEL = 'A local model';
export const MODEL_LEAD = 'Optional. A model on this computer sorts new transactions and names your chats. Without one, your rules and Review sort them.';
export const inDocker = (card: string) => (card ? `On your graphics card (${card}), in Docker` : 'On your graphics card, in Docker');
export const IN_DOCKER_LINE = 'It runs with no way out to the internet.';
export const USE_CARD = 'Use it';
export const IN_APP = "In Ollama's own app";
export const D13 = "Ollama's own app runs outside Docker, so Steward can't cut off its internet access the way it does for a model in Docker. Your transaction descriptions, statement pages and redacted questions go to it on this computer.";
export const OLLAMA_URL = 'https://ollama.com/download';                              // "Ollama" in IN_APP's card links here
export const CHECK_OLLAMA = 'Check for Ollama';
export const USE_OLLAMA = "Use Ollama's app";
export const NO_OLLAMA = "Ollama isn't answering on this computer. Install it or open it, then check again. If it is open and this still says so, Docker can't reach it here, and sorting stays with your rules and Review.";
export const ollamaFound = (version: string) => `Ollama ${version} is answering.`;
export const NEEDS_CARD = 'Needs a graphics card. Your rules and Review sort without one.';
export const GPU_GUIDE_LINE = 'A card Docker can use on Linux is set up by hand.';     // "by hand" links to GPU_GUIDE
export const GPU_GUIDE = 'https://github.com/steward-money/steward/blob/main/docs/guides/gpu.md';
export const getSorting = (gb: string) => `Download the sorting model, ${gb} GB`;
export const getScans = (gb: string) => `Download the model for scanned pages, ${gb} GB`;
export const SCANS_NEED = 'Scanned pages need a graphics card with 8 GB of memory.';
export const DOWNLOADING_MODEL = 'Downloading';
export const STOP_DOWNLOAD = 'Stop the download';
export const DOWNLOAD_STOPPED = 'The download stopped. Start it again and it carries on from where it stopped.';
export const SORTING_READY = 'The sorting model is ready';
export const SCANS_READY = 'The model for scanned pages is ready';
export const STOP_USING = 'Stop using the model';
export const STOPPED_USING = 'The model is kept on this computer and no longer used.';
export const USE_AGAIN = 'Use it again';
// While a change of where runs: Ollama's image downloading (with sizes once Docker says them), then the start.
export const OLLAMA_DOWNLOADING = 'Downloading Ollama';
export const ollamaDownloading = (done: number, total: number) => downloading(done, total).replace(/^Downloading/, OLLAMA_DOWNLOADING);
export const OLLAMA_STARTING = 'Starting Ollama';
export const APP_CONNECTING = "Connecting to Ollama's app";
export const MODEL_STOPPING = 'Stopping the model';
export const MODEL_ERRORS: Record<ModelError, string> = {
  not_on: 'Add Ask first.', offline: "Docker couldn't download Ollama. Check this computer's connection.",
  disk_full: "This computer ran out of disk space downloading the model. Free some space, then try again.",
  compose: "Docker couldn't start Ollama.", no_ollama: NO_OLLAMA,
  needs_disk: "There isn't enough free disk for this download.",
  disk_unknown: "Steward couldn't check the free disk, so the download didn't start. Check this computer again, then try.",
  busy: 'One download at a time.',
};

// Restore from a backup on a new computer (screens/RestoreNew.tsx). The spare key is typed into Steward's own first run,
// never into this window. RESTORE_NEW_WORDS are Steward's sentences for a refused restore, kept word for word by
// tests/test_new_pc_restore.py (src/steward/services/new_pc_restore.py's WORDS).
const COULDNT = "The restore couldn't run. Nothing changed.";
export const RESTORE_NEW_WORDS: Record<string, string> = {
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
  running: COULDNT, interrupted: COULDNT, no_install: COULDNT, no_kept: COULDNT,
};
// The codes of a start that kept the pending restore (new_pc_restore.HALTED_CODES): its books may be partly moved.
export const RESTORE_NEW_HALTED: ReadonlySet<string> = new Set(['stuck', 'unfinished']);
export const RESTORE_FROM_BACKUP = 'Restore from a backup';
export const RESTORE_HEADING = 'Restore from a backup';
export const RESTORE_LEDE = 'For a new computer. Your backups and your spare key bring your books back.';
export const BACKUP_FOLDER = 'Folder with your backups';
export const CANT_READ = "Steward can't read that folder.";
export const canRead = (folder: string) => `Steward can read ${folder}. It can't change anything there.`;
export const foundRuns = (n: number, date: string) => `${n} ${n === 1 ? 'backup' : 'backups'}, the newest from ${date}.`;
export const NO_RUNS = 'No backups in that folder.';
export const ENTER_KEY = 'Enter your spare key';
export const KEY_GOES_TO_STEWARD = 'Your key goes to Steward in the page that opens, never through this window.';
export const RESTORING_BOOKS = 'Restoring your books';
export const STOPPED_TO_RESTORE = "Steward stopped to restore and hasn't started again.";
export const START_STEWARD = 'Start Steward';
// A restore Steward's own start left half done, finished from this window with no terminal (restore_new.finish).
export const FINISH_RESTORE = 'Finish the restore';
export const FINISH_FAILED = "The restore couldn't be finished just now. Nothing was deleted. Try again.";
export const FINISH_REFUSED = "Steward couldn't finish the restore, so it stays stopped. Nothing was deleted. Show this line to someone who can help:";
export const finishHelp = (code: string | null) =>
  `steward restore --resume refused (${code ?? 'no reason given'}). See "A restore that stopped partway" in docs/guides/backups.md.`;
export const RESTORE_STOPPED_PARTWAY = "A restore from a backup stopped partway, so Steward can't start.";
// The manager's own code (restore_new.LOOPING), not one of Steward's: Steward was found starting over and over with a
// folder of backups bound. No runner looks beside it; Finish the restore stops it first and then looks.
export const RESTORE_NEW_LOOPING = 'restarting';
export const KEEPS_STOPPING = 'Steward keeps stopping to finish a restore.';
export const BOOKS_BACK = 'Your books are back. Sign in with the account you had.';
export const AFTER_RESTORE = 'Phone access and Ask are set up again on this computer, from here.';
export const EMPTY_REPLACED = "This computer's empty Steward was replaced.";
export const stillReads = (folder: string) => `Steward can still read ${folder}.`;
export const notRunningReads = (folder: string) =>
  `Steward isn't running. If ${folder} was moved or its drive unplugged, put it back or stop reading it.`;
export const STOP_READING = 'Stop reading it';
export const RESTARTS_ONCE = 'Restarts Steward once.';
export const STILL_EMPTY = 'This Steward is still empty.';
export const NEW_ACCOUNT_INSTEAD = 'Make a new account instead';

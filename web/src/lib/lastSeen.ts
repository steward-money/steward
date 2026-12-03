// The asleep page (public/offline/asleep.html) says when this device last reached Steward. The time is a number in this
// browser's storage, written when Steward answers (api/client.ts); it never leaves the device.
export const LAST_SEEN = 'steward-last-seen';
const MINUTE = 60_000;
let noted = -Infinity;

/** Notes that Steward answered, at most once a minute. */
export function noteReached(now = Date.now()): void {
  if (now - noted < MINUTE) return;
  noted = now;
  try {
    localStorage.setItem(LAST_SEEN, String(now));
  } catch { /* storage refused (a private window, a full disk): the asleep page leaves the time out */ }
}

// The offline pages' one script (simple install spec C9), cached by sw.js. Try again loads the address again, and the
// asleep page says when this device last reached Steward: the time src/lib/lastSeen.ts keeps in this browser's storage.
// The page's CSP requires Trusted Types, so it writes text only, never markup.
document.querySelector('[data-try-again]').addEventListener('click', () => { location.reload(); });

const line = document.querySelector('[data-last-seen]');
if (line) {
  let when = 0;
  try {
    when = Number(localStorage.getItem('steward-last-seen'));
  } catch { /* storage refused: leave the time out */ }
  if (Number.isFinite(when) && when > 0) {
    const time = line.querySelector('time');
    time.textContent = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(when);
    time.dateTime = new Date(when).toISOString();
    line.hidden = false;
  }
}

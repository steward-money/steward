// Steward's service worker (simple install spec C9). It gives the installed app a page of its own when Steward can't be
// reached: on this computer, "Steward isn't running"; anywhere else, "Steward's computer isn't answering".
// It keeps exactly the files those two pages need, written once at install. It never keeps a page of the app, an
// asset or an answer from /api/, and it writes nothing while it runs: a window that can't reach Steward says so instead
// of showing an app whose every request fails, and nothing cached can outlive an update. Every request but a
// navigation and the offline files is left to the browser. It runs under default-src 'self' (steward/api/headers.py).
const CACHE = 'steward-offline-v1';
const OFFLINE_FILES = ['/offline/not-running.html', '/offline/asleep.html', '/offline/offline.css', '/offline/offline.js', '/favicon.svg'];
// What a proxy in front of Steward (steward-proxy, tailscale serve) answers while Steward is down.
const UNREACHABLE = [502, 503, 504];
const THIS_COMPUTER = ['localhost', '127.0.0.1', '[::1]'];

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(OFFLINE_FILES)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(caches.keys()
    .then((names) => Promise.all(names.filter((n) => n.startsWith('steward-') && n !== CACHE).map((n) => caches.delete(n))))
    .then(() => self.clients.claim()));
});

const offlinePage = () =>
  caches.match(THIS_COMPUTER.includes(self.location.hostname) ? '/offline/not-running.html' : '/offline/asleep.html');

async function navigate(request) {
  let response;
  try {
    response = await fetch(request);
  } catch (error) {
    const page = await offlinePage();
    if (page) return page;
    throw error;
  }
  if (!UNREACHABLE.includes(response.status)) return response;
  return (await offlinePage()) || response;
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (request.method === 'GET' && OFFLINE_FILES.includes(url.pathname)) {
    event.respondWith(caches.match(url.pathname).then((kept) => kept || fetch(request)));
  } else if (request.mode === 'navigate') {
    event.respondWith(navigate(request));
  }
});

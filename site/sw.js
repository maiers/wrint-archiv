// Stale-while-revalidate for the page shell and data, cache-first for (content-hashed) covers.
// GitHub Pages sends max-age=600, so without this every visit waits on the network after 10 minutes.
const CACHE = 'wrint-v1';
const SHELL = ['./', 'data/list.json', 'data/desc.json', 'data/summaries.json', 'data/chapters.json', 'data/meta.json', 'feeds/index.json'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => Promise.allSettled(SHELL.map(u => c.add(u)))).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});

self.addEventListener('fetch', e => {
  const req = e.request, url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== location.origin) return;   // audio etc. goes straight to the network
  const p = url.pathname;
  if (/\/img\/[^/]+\.jpg$/.test(p)) return void e.respondWith(cacheFirst(req));
  if (req.mode === 'navigate' || /\/data\/(list|desc|summaries|chapters|meta)\.json$/.test(p) || /\/feeds\/index\.json$/.test(p))
    return void e.respondWith(staleWhileRevalidate(req));
});

async function cacheFirst(req) {
  const c = await caches.open(CACHE), hit = await c.match(req);
  if (hit) return hit;
  const res = await fetch(req);
  if (res.ok) c.put(req, res.clone());
  return res;
}

async function staleWhileRevalidate(req) {
  const c = await caches.open(CACHE);
  const hit = await c.match(req, { ignoreSearch: true });
  // 'no-cache' skips the 10 min HTTP cache so the next visit gets what is current
  const net = fetch(req, { cache: 'no-cache' }).then(res => { if (res.ok) c.put(req, res.clone()); return res; });
  if (hit) { net.catch(() => {}); return hit; }
  return net;
}

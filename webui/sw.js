/* qBot: bildirimleri tarayıcı kapalıyken de gösterir. Uyandırılınca neyin yeni olduğunu qBot'a sorar. */
const ASK = {method: 'POST', credentials: 'same-origin', headers: {'X-QBot': '1', 'Content-Type': 'application/json'}};
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('push', e => e.waitUntil((async () => {
  let rows = [];
  try {
    const sub = await self.registration.pushManager.getSubscription();
    const r = await fetch('/ui/api/pushnews', {...ASK, body: JSON.stringify({url: sub ? sub.endpoint : ''})});
    if (r.ok) rows = (await r.json()).list;
  } catch (x) { /* qBot'a ulaşılamadı: yine de haber verilir */ }
  const pages = await self.clients.matchAll({type: 'window'});
  if (rows.length && pages.some(c => c.focused && new URL(c.url).pathname === '/')) return;   /* açık sayfa kendi kutucuğunu gösteriyor */
  if (!rows.length) rows = [{id: 0, x: 'qBot', p: 'ntl'}];
  for (const n of rows) {
    const [title, ...rest] = n.x.split('\n');
    await self.registration.showNotification(title.slice(0, 90) || 'qBot', {
      body: rest.join('\n').trim().slice(0, 300), tag: 'qbot' + n.id, icon: '/ui/icons/icon-192.png', badge: '/ui/icons/badge-96.png',
      timestamp: (n.t || Date.now() / 1000) * 1000, requireInteraction: !!n.c, data: n.p || 'ntl'});
  }
})()));
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const to = e.notification.data;
  e.waitUntil((async () => {
    const pages = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
    const page = pages.find(c => new URL(c.url).pathname === '/');
    if (!page) return self.clients.openWindow('/#' + to);
    await page.focus();
    page.postMessage({go: to});
  })());
});
/* bağlantı yokken tarayıcının hata sayfası yerine yeniden dene düğmesi */
self.addEventListener('fetch', e => {
  if (e.request.mode !== 'navigate' || new URL(e.request.url).pathname !== '/') return;
  e.respondWith(fetch(e.request).catch(() => new Response(`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>qBot</title><style>body{margin:0;min-height:100vh;display:grid;place-content:center;justify-items:center;gap:26px;background:#080c1c;color:#eef1fb;font:600 20px system-ui,sans-serif}a{width:74px;height:74px;border-radius:50%;display:grid;place-items:center;font-size:34px;color:#fff;text-decoration:none;background:linear-gradient(135deg,#22d3ee,#6366f1 50%,#a855f7)}</style><b>qBot</b><a href="/">&#8635;</a>`, {headers: {'Content-Type': 'text/html; charset=utf-8'}})));
});
